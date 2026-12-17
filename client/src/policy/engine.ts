// One shell decision from a policy module on disk (TEMPA-123b), in whichever process runs it: the hook itself, or
// the resident evaluator (TEMPA-123c) that keeps modules and the grammar warm between hook processes.
import type { Context } from "../context.js";
import type { Decision, PolicyWasm } from "../generated/index.js";
import { bashParser } from "./grammar.js";
import type { BashEvent } from "./evaluate.js";
import { EvaluationError, LocalEvaluator, decideShell } from "./evaluate.js";
import { ModuleError, SUPPORTED_ABI_MAJOR, abiMajor, loadModule } from "./opa.js";
import { readModule } from "./modules.js";

/** Why a call went to /v1/decide instead (the `local_fallback` attribute of its policy.decision event). */
export type LocalFallback =
  "disabled" | "no_module" | "not_downloaded" | "abi" | "load_error" | "evaluation_error";

export type LocalResult =
  | {
      ok: true;
      decision: Decision;
      /** The server would add PyPI data: ask it first, keep this for when it cannot be reached. */
      needsServer: boolean;
      /** The module's sha256. */
      module: string;
    }
  | { ok: false; fallback: LocalFallback; detail?: string };

/** What a decision needs: the module the signed profile names, the event, and the profile's defaults. */
export interface DecisionRequest {
  wasm: PolicyWasm;
  event: BashEvent;
  default_decision: "allow" | "deny" | "ask";
  bundle_version: string;
}

const evaluators = new Map<string, Promise<LocalEvaluator>>();

/** One evaluator per module per process: loading costs ~20–30 ms, a warm decision ~0.2 ms. */
export function evaluatorFor(sha256: string, wasm: Uint8Array, abi: string): Promise<LocalEvaluator> {
  let ready = evaluators.get(sha256);
  if (!ready) {
    ready = Promise.all([loadModule(wasm, abi), bashParser()]).then(
      ([module, parser]) => new LocalEvaluator(module, parser),
    );
    ready.catch(() => evaluators.delete(sha256));
    evaluators.set(sha256, ready);
  }
  return ready;
}

/** The decision from the module on disk, verified against the request's hash. Never throws. */
export async function decideWithModule(ctx: Context, request: DecisionRequest): Promise<LocalResult> {
  const { wasm } = request;
  if (abiMajor(wasm.abi) !== SUPPORTED_ABI_MAJOR) return { ok: false, fallback: "abi", detail: wasm.abi };
  // Read and hashed on every decision (~1 ms): a module file changed after the download is never used.
  const bytes = readModule(ctx, wasm);
  if (!bytes) return { ok: false, fallback: "not_downloaded" };
  return decideWithBytes(bytes, request);
}

/**
 * The decision from module bytes the caller has verified against `request.wasm.sha256` (the cache, or a Copilot
 * cloud agent bundle committed to the repo, TEMPA-163). Never throws.
 */
export async function decideWithBytes(bytes: Uint8Array, request: DecisionRequest): Promise<LocalResult> {
  const { wasm } = request;
  if (abiMajor(wasm.abi) !== SUPPORTED_ABI_MAJOR) return { ok: false, fallback: "abi", detail: wasm.abi };
  let evaluator: LocalEvaluator;
  try {
    evaluator = await evaluatorFor(wasm.sha256, bytes, wasm.abi);
  } catch (err) {
    return { ok: false, fallback: "load_error", detail: (err as Error).message };
  }
  try {
    const { decision, needsServer } = decideShell(
      evaluator,
      request.event,
      request.default_decision,
      request.bundle_version,
    );
    return { ok: true, decision, needsServer, module: wasm.sha256 };
  } catch (err) {
    const kind = err instanceof EvaluationError || err instanceof ModuleError ? "" : "unexpected: ";
    return { ok: false, fallback: "evaluation_error", detail: `${kind}${(err as Error).message}` };
  }
}
