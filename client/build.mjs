// Bundles the CLI into one self-contained file, dist/tempa.js, with dist/THIRD_PARTY_NOTICES.md: the licence of
// every package inside it (TEMPA-110), which the npm package and every plugin ship next to the CLI.
import { build } from "esbuild";
import { chmodSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { embedWasm, embeddedInputs } from "./embed-wasm.mjs";

const here = fileURLToPath(new URL(".", import.meta.url));
const { version } = JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8"));

const result = await build({
  entryPoints: ["src/main.ts"],
  outfile: "dist/tempa.js",
  bundle: true,
  platform: "node",
  target: "node20",
  format: "esm",
  banner: {
    js: "#!/usr/bin/env node\nimport { createRequire as __tempaCreateRequire } from 'node:module';\nconst require = __tempaCreateRequire(import.meta.url);",
  },
  define: { __TEMPA_VERSION__: JSON.stringify(version) },
  // The bash grammar and the tree-sitter runtime, so the CLI and the plugins' bin/tempa.mjs stay one file for
  // local policy evaluation (TEMPA-123b).
  plugins: [embedWasm],
  metafile: true,
  logLevel: "warning",
});

chmodSync("dist/tempa.js", 0o755);

// The notices are TypeScript (plugins/notices.ts), bundled into a temporary file first like build-plugins.mjs.
const dir = mkdtempSync(join(tmpdir(), "tempa-notices-"));
try {
  const outfile = join(dir, "notices.mjs");
  await build({
    entryPoints: [join(here, "plugins/notices.ts")],
    outfile,
    bundle: true,
    platform: "node",
    target: "node20",
    format: "esm",
    logLevel: "warning",
  });
  const { NOTICES, writeNotices } = await import(pathToFileURL(outfile).href);
  // Metafile paths are relative to the working directory, which is client/ (pnpm --filter runs scripts there).
  const inputs = [...Object.keys(result.metafile.inputs).map((p) => resolve(p)), ...embeddedInputs()];
  writeNotices(inputs, join("dist", NOTICES));
} finally {
  rmSync(dir, { recursive: true, force: true });
}
