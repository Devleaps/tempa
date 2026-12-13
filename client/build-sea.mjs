// Builds the standalone tempa binary for this machine (TEMPA-112, docs/binaries.md), or its checksums.
// The build is TypeScript (client/sea/), bundled with esbuild into a temporary file first, like build-plugins.mjs.
// Usage: node client/build-sea.mjs build [--target <target>] [--out <dir>] | checksums <dir>
import { build } from "esbuild";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { embedWasm } from "./embed-wasm.mjs";

const here = fileURLToPath(new URL(".", import.meta.url));
const dir = mkdtempSync(join(tmpdir(), "tempa-build-sea-"));
try {
  const outfile = join(dir, "build-sea.mjs");
  await build({
    entryPoints: [join(here, "sea/cli.ts")],
    outfile,
    bundle: true,
    platform: "node",
    target: "node20",
    format: "esm",
    logLevel: "warning",
  });
  const { main } = await import(pathToFileURL(outfile).href);
  // esbuild and the CLI's own build plugin are handed in: the temporary bundle cannot resolve packages from the
  // temp directory.
  process.exitCode = await main(process.argv.slice(2), join(here, ".."), build, [embedWasm]);
} finally {
  rmSync(dir, { recursive: true, force: true });
}
