import { readFile } from "node:fs/promises";
import path from "node:path";
import type { DocPage } from "./docs";

/**
 * Where the docs are: `docs/` at the repository root, next to `web/`. The standalone server changes into
 * `web/` before it starts, and `next.config.ts` traces the public files into its bundle, so the same path
 * works in development, in tests and in the image (TEMPA-104).
 */
export function docsDir(cwd: string = process.cwd()): string {
  return path.join(cwd, "..", "docs");
}

/** The repository's security policy, for /security (TEMPA-107); traced into the image like the docs. */
export async function readSecurityPolicy(cwd: string = process.cwd()): Promise<string | null> {
  try {
    return await readFile(path.join(cwd, "..", "SECURITY.md"), "utf8");
  } catch {
    return null;
  }
}

/** The file of an allowlisted page; null when it is missing. Only `DocPage.file` names a file, never a request. */
export async function readDoc(page: DocPage, dir: string = docsDir()): Promise<string | null> {
  try {
    return await readFile(path.join(dir, page.file), "utf8");
  } catch {
    return null;
  }
}
