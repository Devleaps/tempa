// node client/build-sea.mjs build [--out DIR]: the standalone binary for this machine (TEMPA-112), with its
// SBOM, checked by running it. node client/build-sea.mjs checksums DIR: `<binary>.sha256` for every binary in
// DIR, after signing (signing changes the bytes). See docs/binaries.md.
import { spawnSync } from "node:child_process";
import { randomUUID, createHash } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";

import type { build as Build, Plugin } from "esbuild";

import type { BundledPackage, Target } from "./build.js";
import {
  MIN_BUILD_NODE,
  binaryName,
  checksumLine,
  hostTarget,
  packageDirs,
  sbom,
  seaConfig,
  supportsBuildSea,
} from "./build.js";

/** Parses a command with the embedded bash grammar: the binary carries it (TEMPA-123b). */
const POLICY_PARSE = ["policy", "parse", "cd src && echo x > out.txt"];

function fail(message: string): never {
  throw new Error(message);
}

function option(argv: string[], name: string): string | undefined {
  const at = argv.indexOf(name);
  return at >= 0 ? argv[at + 1] : undefined;
}

function run(command: string, args: string[]): string {
  const r = spawnSync(command, args, { encoding: "utf8" });
  if (r.status !== 0)
    fail(`${command} ${args.join(" ")} failed: ${(r.stderr || r.stdout || String(r.error)).trim()}`);
  return r.stdout;
}

function readPackage(dir: string): BundledPackage | undefined {
  try {
    const p = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as Record<string, unknown>;
    if (typeof p.name !== "string" || typeof p.version !== "string") return undefined;
    return {
      name: p.name,
      version: p.version,
      ...(typeof p.license === "string" ? { license: p.license } : {}),
    };
  } catch {
    return undefined;
  }
}

async function buildBinary(
  argv: string[],
  root: string,
  build: typeof Build,
  plugins: Plugin[],
): Promise<number> {
  const client = join(root, "client");
  const target =
    hostTarget(process.platform, process.arch) ?? fail(`no binary for ${process.platform}-${process.arch}`);
  const wanted = option(argv, "--target");
  if (wanted && wanted !== target)
    fail(
      `--target ${wanted}: build each target on its own platform (this is ${target}); see docs/binaries.md`,
    );
  // --bundle-only: the SEA's main script, run with this Node (any Node 20+): what CI checks on every PR.
  const bundleOnly = argv.includes("--bundle-only");
  if (!bundleOnly && !supportsBuildSea(process.version))
    fail(`Node ${MIN_BUILD_NODE} or newer builds the binary (node --build-sea); this is ${process.version}`);
  const out = resolve(option(argv, "--out") ?? join(root, "dist", "sea"));
  mkdirSync(out, { recursive: true });
  const { version } = JSON.parse(readFileSync(join(client, "package.json"), "utf8")) as { version: string };

  // One CommonJS file: the SEA's main script.
  const main = join(out, "tempa.cjs");
  const result = await build({
    entryPoints: [join(client, "src/main.ts")],
    outfile: main,
    bundle: true,
    platform: "node",
    target: "node20",
    format: "cjs",
    // CommonJS has no import.meta: the file's own URL, which in a SEA is the binary's (process.execPath).
    banner: { js: 'var __tempa_import_meta_url = require("node:url").pathToFileURL(__filename).href;' },
    define: { __TEMPA_VERSION__: JSON.stringify(version), "import.meta.url": "__tempa_import_meta_url" },
    // The bash grammar and the tree-sitter runtime inside, as in dist/tempa.js (client/embed-wasm.mjs).
    plugins,
    metafile: true,
    // Metafile paths are relative to this directory.
    absWorkingDir: client,
    logLevel: "warning",
  });
  const inputs = Object.keys(result.metafile?.inputs ?? {}).map((p) => resolve(client, p));
  const packages = packageDirs(inputs)
    .map(readPackage)
    .filter((p): p is BundledPackage => p !== undefined);
  // The MCP SDK is always inside: none found means the SBOM would be wrong, not that there is nothing.
  if (!packages.length) fail("found no bundled npm packages for the SBOM in esbuild's metafile");
  if (bundleOnly) {
    const printed = run(process.execPath, [main, "--version"]).trim();
    if (printed !== version)
      fail(`tempa.cjs --version printed ${JSON.stringify(printed)}, expected ${version}`);
    run(process.execPath, [main, ...POLICY_PARSE]);
    console.log(
      `${main}: tempa ${version}, CommonJS, runs on Node ${process.version}, ${packages.length} bundled package(s)`,
    );
    return 0;
  }

  const name = binaryName(target as Target);
  const binary = join(out, name);
  const config = join(out, "sea-config.json");
  writeFileSync(config, `${JSON.stringify(seaConfig(main, binary), null, 2)}\n`);
  run(process.execPath, ["--build-sea", config]);
  // macOS runs only signed code on Apple silicon: an ad-hoc signature until the release signs it for real.
  if (process.platform === "darwin") run("codesign", ["--sign", "-", "--force", binary]);

  const reported = run(binary, ["--version"]).trim();
  if (reported !== version)
    fail(`${name} --version printed ${JSON.stringify(reported)}, expected ${version}`);
  run(binary, POLICY_PARSE);

  const bom = sbom({
    version,
    target: target as Target,
    nodeVersion: process.version,
    packages,
    timestamp: new Date().toISOString(),
    serialNumber: `urn:uuid:${randomUUID()}`,
  });
  writeFileSync(join(out, `${name}.cdx.json`), `${JSON.stringify(bom, null, 2)}\n`);
  console.log(
    `${binary}: tempa ${version} on Node ${process.version}, ${packages.length} bundled package(s)`,
  );
  return 0;
}

function checksums(argv: string[]): number {
  const dir = resolve(argv[0] ?? fail("usage: build-sea.mjs checksums DIR"));
  const files = readdirSync(dir)
    .filter((f) => /^tempa-[a-z0-9-]+(\.exe)?$/.test(f))
    .sort();
  if (!files.length) fail(`no tempa-<target> binaries in ${dir}`);
  for (const f of files) {
    const line = checksumLine(
      createHash("sha256")
        .update(readFileSync(join(dir, f)))
        .digest("hex"),
      f,
    );
    writeFileSync(join(dir, `${f}.sha256`), `${line}\n`);
    console.log(line);
  }
  return 0;
}

/**
 * `build` is esbuild's and `plugins` the CLI's own build plugins (client/embed-wasm.mjs), passed in by
 * build-sea.mjs, so this bundle carries neither.
 */
export async function main(
  argv: string[],
  root: string,
  build: typeof Build,
  plugins: Plugin[] = [],
): Promise<number> {
  const [command, ...rest] = argv;
  try {
    if (command === "build") return await buildBinary(rest, root, build, plugins);
    if (command === "checksums") return checksums(rest);
    fail("usage: node client/build-sea.mjs build [--target T] [--out DIR] | checksums DIR");
  } catch (err) {
    console.error(`build-sea: ${(err as Error).message}`);
    return 1;
  }
}
