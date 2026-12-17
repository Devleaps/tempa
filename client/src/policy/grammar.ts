// A ready tree-sitter parser for bash, loaded once per process: the grammar and the runtime from the CLI bundle
// (embedded.ts), or from node_modules when run from source.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { gunzipSync } from "node:zlib";

import { Language, Parser } from "web-tree-sitter";

import { EMBEDDED_WASM } from "./embedded.js";

let ready: Promise<Parser> | undefined;

function wasmBytes(embedded: string | undefined, module: string): Uint8Array {
  if (embedded) return new Uint8Array(gunzipSync(Buffer.from(embedded, "base64")));
  return new Uint8Array(readFileSync(createRequire(import.meta.url).resolve(module)));
}

async function load(): Promise<Parser> {
  const runtime = wasmBytes(EMBEDDED_WASM.runtime, "web-tree-sitter/web-tree-sitter.wasm");
  await Parser.init({ wasmBinary: runtime });
  const bash = await Language.load(wasmBytes(EMBEDDED_WASM.bash, "tree-sitter-bash/tree-sitter-bash.wasm"));
  const parser = new Parser();
  parser.setLanguage(bash);
  return parser;
}

/** The bash parser; the first call loads the grammar (about 10 ms). */
export function bashParser(): Promise<Parser> {
  ready ??= load().catch((err: unknown) => {
    ready = undefined;
    throw err;
  });
  return ready;
}
