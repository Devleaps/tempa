// TEMPA-122 spike, question 2: evaluate every Rego query the Python server ran (out/cases.json) with
// build/policy.wasm through @open-policy-agent/opa-wasm, and compare the results.
// Usage: node compare-rego.mjs
import { readFileSync, writeFileSync } from "node:fs";
import { performance } from "node:perf_hooks";

import { WASM_URL, hostBuiltins, load } from "./opa.mjs";

const t0 = performance.now();
const wasm = readFileSync(WASM_URL);
const policy = await load(wasm);
const loadMs = performance.now() - t0;

const cases = JSON.parse(readFileSync(new URL("./out/cases.json", import.meta.url), "utf8"));

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((k) => [k, canonical(value[k])]),
    );
  }
  return value;
}

/**
 * The rule's elements as sorted canonical JSON strings, like dump_cases.normalise.
 * `decisions[d] if { ... }` is Rego v1 for `decisions[d] := true`: an object keyed by the decision, not a
 * set. OPA serialises the non-string keys as JSON strings; regopy does the same. A `contains` rule (a
 * real set) comes back as an array.
 */
export function normalise(entrypoint, output) {
  if (!output.length) return [];
  const value = output[0].result;
  const elements = Array.isArray(value)
    ? value
    : Object.keys(value ?? {}).map((k) => (entrypoint.endsWith("/guidance_activations") ? k : JSON.parse(k)));
  return elements
    .map((v) => (entrypoint.endsWith("/guidance_activations") ? v : JSON.stringify(canonical(v))))
    .sort();
}

let queries = 0;
let same = 0;
const mismatches = [];
const timings = [];
for (const c of cases) {
  for (const q of c.queries) {
    queries++;
    if (!(q.entrypoint in policy.entrypoints)) {
      // regopy compiles an entrypoint for a rule the package does not define; it is always undefined
      if (q.result.length === 0) same++;
      else mismatches.push({ command: c.command, entrypoint: q.entrypoint, python: q.result, wasm: "absent" });
      continue;
    }
    const start = performance.now();
    const output = policy.evaluate(q.input, q.entrypoint);
    timings.push(performance.now() - start);
    const got = normalise(q.entrypoint, output);
    const want = q.entrypoint.endsWith("/guidance_activations")
      ? q.result
      : q.result.map((s) => JSON.stringify(canonical(JSON.parse(s)))).sort();
    if (JSON.stringify(got) === JSON.stringify(want)) same++;
    else mismatches.push({ command: c.command, entrypoint: q.entrypoint, python: q.result, wasm: got });
  }
}
timings.sort((a, b) => a - b);
const pct = (p) => timings[Math.min(timings.length - 1, Math.floor(timings.length * p))].toFixed(3);
const summary = {
  node: process.version,
  wasm_bytes: wasm.length,
  load_ms: Number(loadMs.toFixed(1)),
  queries,
  identical: same,
  mismatches: mismatches.length,
  per_query_ms: { p50: pct(0.5), p95: pct(0.95), p99: pct(0.99), max: pct(1) },
  builtins_needed_from_host: hostBuiltins(policy),
};
console.log(JSON.stringify(summary, null, 1));
writeFileSync(
  new URL("./out/compare-rego.json", import.meta.url),
  JSON.stringify({ summary, mismatches }, null, 1),
);
for (const m of mismatches.slice(0, 10)) console.log(JSON.stringify(m));
