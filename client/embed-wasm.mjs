// The esbuild plugin that puts the bash grammar and the tree-sitter runtime into a bundle as gzipped base64
// (src/policy/embedded.ts, TEMPA-123b), shared by build.mjs (dist/tempa.js) and build-sea.mjs (the standalone
// binary, TEMPA-112), so both stay one file.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { gzipSync } from "node:zlib";

const require = createRequire(import.meta.url);

/** The embedded files, by module path. They are part of the bundle, so their packages need a notice too. */
const EMBEDDED = ["tree-sitter-bash/tree-sitter-bash.wasm", "web-tree-sitter/web-tree-sitter.wasm"];

/** Absolute paths of the embedded files: inputs of the bundle that esbuild's metafile does not list. */
export const embeddedInputs = () => EMBEDDED.map((module) => require.resolve(module));

export const embedWasm = {
  name: "tempa-embed-wasm",
  setup(b) {
    b.onLoad({ filter: /[\\/]src[\\/]policy[\\/]embedded\.ts$/ }, () => {
      const packed = (module) =>
        gzipSync(readFileSync(require.resolve(module)), { level: 9 }).toString("base64");
      const [bash, runtime] = EMBEDDED.map(packed);
      return {
        contents: `export const EMBEDDED_WASM = { bash: ${JSON.stringify(bash)}, runtime: ${JSON.stringify(runtime)} };\n`,
        loader: "ts",
      };
    });
  },
};
