// Builds every harness's plugin from plugins/core and plugins/overlays into dist/plugins/<harness>/ (TEMPA-140).
// The build is TypeScript (client/plugins/) that shares the capability matrices with the CLI, so it is bundled
// with esbuild into a temporary file first; this runs on Node 20 without a TypeScript loader.
// Usage: node client/build-plugins.mjs [--out <dir>] [--cli client/dist/tempa.js] [--harness <id>]...
// [--repos-out <dir>] (each plugin repository's tree, TEMPA-171); --released and --repos list without building.
import { build } from "esbuild";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const dir = mkdtempSync(join(tmpdir(), "tempa-build-plugins-"));
try {
  const outfile = join(dir, "build-plugins.mjs");
  await build({
    entryPoints: [join(here, "plugins/cli.ts")],
    outfile,
    bundle: true,
    platform: "node",
    target: "node20",
    format: "esm",
    logLevel: "warning",
  });
  const { main } = await import(pathToFileURL(outfile).href);
  process.exitCode = main(process.argv.slice(2), join(here, ".."));
} finally {
  rmSync(dir, { recursive: true, force: true });
}
