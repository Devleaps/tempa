// A minimal tar.gz writer (POSIX ustar, regular files only) for uploading a library pack (TEMPA-117).
import { lstatSync, readFileSync, readdirSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { gzipSync } from "node:zlib";

export class PackFolderError extends Error {}

export interface TarFile {
  path: string;
  data: Uint8Array;
  executable: boolean;
}

const BLOCK = 512;

/** The regular files under `root`, sorted, `.git` left out; a link or device is an error (a pack has none). */
export function filesOf(root: string): TarFile[] {
  const files: TarFile[] = [];
  const walk = (dir: string): void => {
    for (const name of readdirSync(dir).sort()) {
      const full = join(dir, name);
      const rel = relative(root, full).split(sep).join("/");
      if (rel === ".git") continue;
      const info = lstatSync(full);
      if (info.isSymbolicLink())
        throw new PackFolderError(`${rel}: a symbolic link; a pack has regular files only`);
      if (info.isDirectory()) walk(full);
      else if (info.isFile())
        files.push({ path: rel, data: readFileSync(full), executable: (info.mode & 0o111) !== 0 });
      else throw new PackFolderError(`${rel}: not a regular file`);
    }
  };
  walk(root);
  return files;
}

function field(header: Uint8Array, offset: number, length: number, value: string): void {
  const bytes = new TextEncoder().encode(value);
  if (bytes.length > length) throw new PackFolderError(`tar field too long: ${value}`);
  header.set(bytes, offset);
}

function octal(value: number, length: number): string {
  return value.toString(8).padStart(length - 1, "0") + "\0";
}

/** `path` as ustar's name (100 bytes) and prefix (155 bytes), split at a slash. */
function splitPath(path: string): [string, string] {
  const size = new TextEncoder().encode(path).length;
  if (size <= 100) return [path, ""];
  for (let i = path.lastIndexOf("/"); i > 0; i = path.lastIndexOf("/", i - 1)) {
    const name = path.slice(i + 1);
    const prefix = path.slice(0, i);
    if (new TextEncoder().encode(name).length <= 100 && new TextEncoder().encode(prefix).length <= 155)
      return [name, prefix];
  }
  throw new PackFolderError(`${path}: the path is too long for a pack`);
}

function header(file: TarFile, mtime: number): Uint8Array {
  const block = new Uint8Array(BLOCK);
  const [name, prefix] = splitPath(file.path);
  field(block, 0, 100, name);
  field(block, 100, 8, octal(file.executable ? 0o755 : 0o644, 8));
  field(block, 108, 8, octal(0, 8));
  field(block, 116, 8, octal(0, 8));
  field(block, 124, 12, octal(file.data.length, 12));
  field(block, 136, 12, octal(mtime, 12));
  block.fill(0x20, 148, 156); // the checksum counts as spaces while it is computed
  field(block, 156, 1, "0");
  field(block, 257, 6, "ustar\0");
  field(block, 263, 2, "00");
  field(block, 345, 155, prefix);
  const sum = block.reduce((total, byte) => total + byte, 0);
  field(block, 148, 8, sum.toString(8).padStart(6, "0") + "\0 ");
  return block;
}

/** The files as a gzipped tar. */
export function tarGz(files: TarFile[], mtime = 0): Uint8Array {
  const parts: Uint8Array[] = [];
  for (const file of files) {
    parts.push(header(file, mtime), file.data);
    const pad = (BLOCK - (file.data.length % BLOCK)) % BLOCK;
    if (pad) parts.push(new Uint8Array(pad));
  }
  parts.push(new Uint8Array(BLOCK * 2));
  return gzipSync(Buffer.concat(parts));
}
