// Loads build/policy.wasm with the one host built-in the SDK lacks.
import { readFileSync } from "node:fs";

import { loadPolicy } from "@open-policy-agent/opa-wasm";

/**
 * regex.find_n is not compiled into OPA's wasm runtime and @open-policy-agent/opa-wasm 1.10.0 does not
 * implement it either ("not implemented: built-in function 15: regex.find_n"). JS RegExp is close
 * enough to RE2 for the patterns in the bundles (no lookaround, no backreferences).
 */
export const customBuiltins = {
  "regex.find_n": (pattern, value, n) => {
    const matches = [...value.matchAll(new RegExp(pattern, "g"))].map((m) => m[0]);
    return n < 0 ? matches : matches.slice(0, n);
  },
};

export const WASM_URL = new URL("./build/policy.wasm", import.meta.url);

export async function load(wasm = readFileSync(WASM_URL)) {
  return loadPolicy(wasm, undefined, customBuiltins);
}

/** The built-ins the module expects from the host (everything else is compiled into the wasm). */
export function hostBuiltins(policy) {
  const exports = policy.wasmInstance.exports;
  const addr = exports.opa_json_dump(exports.builtins());
  const bytes = new Uint8Array(policy.mem.buffer, addr);
  const end = bytes.indexOf(0);
  return Object.keys(JSON.parse(new TextDecoder().decode(bytes.subarray(0, end))));
}
