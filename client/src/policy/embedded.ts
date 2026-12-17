// The bash grammar and the tree-sitter runtime as gzipped base64, so the CLI stays one file (dist/tempa.js and
// the plugins' bin/tempa.mjs). Empty in the sources: client/build.mjs replaces this module with the files from
// node_modules, and run from source (tests, tsx) the grammar is read from node_modules instead.
export const EMBEDDED_WASM: { bash?: string; runtime?: string } = {};
