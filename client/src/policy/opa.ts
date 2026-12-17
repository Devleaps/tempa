// A compiled policy module (`opa build -t wasm`, TEMPA-123a) loaded with the opa-wasm SDK. Sandboxed like OPA on
// the server (TEMPA-129): the module may only call the pure host built-ins below, never the network
// (`http.send`, `net.*`) or the runtime (`opa.runtime`); a module that imports anything else is refused, and the
// hook asks /v1/decide instead.
import { loadPolicy } from "@open-policy-agent/opa-wasm";

/** Host built-ins a module may import: the SDK's own pure ones and `regex.find_n`. */
export const HOST_BUILTINS = new Set([
  "sprintf",
  "regex.find_n",
  "regex.split",
  "json.is_valid",
  "yaml.is_valid",
  "yaml.marshal",
  "yaml.unmarshal",
]);

/** The WASM ABI major version this CLI can load (OPA's `opa_wasm_abi_version`). */
export const SUPPORTED_ABI_MAJOR = 1;

export class ModuleError extends Error {}

/**
 * regex.find_n is not compiled into OPA's WASM runtime and the SDK does not implement it ("not implemented:
 * built-in function 15: regex.find_n"). JS RegExp is close enough to RE2 for the bundles' patterns (no lookaround,
 * no backreferences); new policies should prefer built-ins OPA compiles into the module.
 */
const CUSTOM_BUILTINS = {
  "regex.find_n": (pattern: string, value: string, n: number): string[] => {
    const matches = [...value.matchAll(new RegExp(pattern, "g"))].map((m) => m[0]);
    return n < 0 ? matches : matches.slice(0, n);
  },
};

export interface PolicyModule {
  entrypoints: ReadonlySet<string>;
  /** The rule set's value for the input; undefined when the module has no such entrypoint or it is undefined. */
  evaluate(entrypoint: string, input: unknown): unknown;
}

interface WasmExports {
  builtins(): number;
  opa_json_dump(addr: number): number;
}

interface Loaded {
  entrypoints: Record<string, number>;
  mem: { buffer: ArrayBuffer };
  wasmInstance: { exports: unknown };
  evaluate(input: unknown, entrypoint: string): { result: unknown }[] | undefined;
}

/** The built-ins the module expects from the host (everything else is compiled into it). */
function hostBuiltins(policy: Loaded): string[] {
  const exports = policy.wasmInstance.exports as WasmExports;
  const addr = exports.opa_json_dump(exports.builtins());
  const bytes = new Uint8Array(policy.mem.buffer, addr);
  const end = bytes.indexOf(0);
  return Object.keys(JSON.parse(new TextDecoder().decode(bytes.subarray(0, end))) as object);
}

export function abiMajor(abi: string): number {
  return Number(abi.split(".")[0]);
}

export async function loadModule(wasm: Uint8Array, abi: string): Promise<PolicyModule> {
  if (abiMajor(abi) !== SUPPORTED_ABI_MAJOR) throw new ModuleError(`unsupported policy module ABI ${abi}`);
  let policy: Loaded;
  try {
    policy = (await loadPolicy(wasm, undefined, CUSTOM_BUILTINS)) as unknown as Loaded;
  } catch (err) {
    throw new ModuleError(`policy module does not load: ${(err as { message?: string }).message ?? err}`);
  }
  const refused = hostBuiltins(policy).filter((name) => !HOST_BUILTINS.has(name));
  if (refused.length)
    throw new ModuleError(`policy module needs built-ins Tempa does not run locally: ${refused}`);
  const entrypoints = new Set(Object.keys(policy.entrypoints));
  return {
    entrypoints,
    evaluate(entrypoint, input) {
      if (!entrypoints.has(entrypoint)) return undefined;
      const out = policy.evaluate(input, entrypoint);
      return out?.[0]?.result;
    },
  };
}
