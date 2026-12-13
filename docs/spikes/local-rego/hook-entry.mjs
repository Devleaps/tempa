// TEMPA-122 spike, question 4: what one hook invocation would do locally. Bundled by bench.mjs with
// esbuild into build/hook/hook.mjs, next to the three .wasm files, and run as a fresh process per call:
//   node build/hook/hook.mjs < event.json
// Prints the decision and where the time went (ms since process start, from performance.now()).
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";
import { setFlagsFromString } from "node:v8";

import { LocalEvaluator } from "./evaluate.mjs";

// Node 20's V8 waits at exit for the background TurboFan tier-up of tree-sitter-bash.wasm (~75 ms).
// A hook process answers once and leaves: Liftoff code is fast enough. Set before any wasm compiles.
if (process.env.TIER_UP !== "1") setFlagsFromString("--liftoff-only");

const t = { imported: performance.now() };
const dir = dirname(fileURLToPath(import.meta.url));
const event = JSON.parse(readFileSync(0, "utf8"));
const evaluator = await LocalEvaluator.create({
  policy: readFileSync(join(dir, "policy.wasm")),
  bash: join(dir, "tree-sitter-bash.wasm"),
  runtime: dir,
});
t.loaded = performance.now();
const first = evaluator.bashRules(event);
t.first_decision = performance.now();
const warm = [0];
for (let i = 0; i < Number(process.env.WARM_RUNS ?? 0); i++) {
  const s = performance.now();
  evaluator.bashRules(event);
  warm.push(performance.now() - s);
}
warm.sort((a, b) => a - b);
process.stdout.write(
  JSON.stringify({
    decisions: first.decisions,
    timings_ms: {
      imported: Number(t.imported.toFixed(1)),
      wasm_and_parser_loaded: Number(t.loaded.toFixed(1)),
      first_decision: Number(t.first_decision.toFixed(1)),
      warm_p50: Number(warm[Math.floor(warm.length / 2)].toFixed(3)),
    },
  }),
);
// A hook answers and leaves: without this, V8's background tier-up of the wasm keeps the process
// alive for tens of milliseconds after the answer is written.
if (process.env.NO_EXIT !== "1") process.exit(0);
