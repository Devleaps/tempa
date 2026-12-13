// TEMPA-122 spike, questions 2 and 3 end to end: for every recorded case, parse with parser.mjs and decide
// with evaluate.mjs + policy.wasm, and compare with what the Python server computed (out/cases.json).
// Usage: node compare.mjs [--verbose]
import { readFileSync, writeFileSync } from "node:fs";
import { performance } from "node:perf_hooks";

import { LocalEvaluator } from "./evaluate.mjs";
import { ParseError, parse } from "./parser.mjs";

const verbose = process.argv.includes("--verbose");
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
const same = (a, b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
const sortedJson = (items) => items.map((i) => JSON.stringify(canonical(i))).sort();

const evaluator = await LocalEvaluator.create();

const counts = {
  cases: cases.length,
  parser: { identical: 0, both_error: 0, node_error_only: 0, python_error_only: 0, different_tree: 0 },
  decisions: { identical: 0, different: 0 },
  outcome: { identical: 0, different: 0 },
  input_documents: { identical: 0, different: 0 },
};
const diffs = { parser: [], decisions: [], inputs: [] };
const timings = [];

/** The strictest outcome, as tempa_api.policy_engine._combine does: deny > ask > guidance > allow > defer. */
function outcome(decisions, guidances) {
  for (const action of ["deny", "ask"]) if (decisions.some((d) => d.action === action)) return action;
  const allow = decisions.some((d) => d.action === "allow");
  if (guidances.length) return allow ? "guidance" : "defer";
  return allow ? "allow" : "defer";
}

for (const c of cases) {
  // parser
  let tree = null;
  let error = null;
  try {
    tree = parse(c.command);
  } catch (err) {
    if (!(err instanceof ParseError)) throw err;
    error = err.message;
  }
  if (c.parse_error && error) counts.parser.both_error++;
  else if (c.parse_error) {
    counts.parser.python_error_only++;
    diffs.parser.push({ command: c.command, python: c.parse_error, node: "parsed" });
  } else if (error) {
    counts.parser.node_error_only++;
    diffs.parser.push({ command: c.command, python: "parsed", node: error });
  } else if (same(tree, c.parsed)) counts.parser.identical++;
  else {
    counts.parser.different_tree++;
    diffs.parser.push({ command: c.command, python: c.parsed, node: tree });
  }

  // end to end
  const event = {
    session_id: "spike",
    source_client: c.queries[0]?.input.event.source_client ?? "claude_code",
    tool_name: "Bash",
    tool_is_bash: true,
    command: c.command,
    parameters: { command: c.command },
    enabled_bundles: c.bundles,
    cwd: c.cwd,
    workspace_root: c.workspace_root,
    home: c.home,
  };
  evaluator.queries = [];
  const start = performance.now();
  const result = evaluator.bashRules(event);
  timings.push(performance.now() - start);

  const python = c.decisions.map((s) => JSON.parse(s));
  if (same(sortedJson(result.decisions), sortedJson(python)) && same(result.guidances.map((g) => g.content).sort(), c.guidances)) {
    counts.decisions.identical++;
  } else {
    counts.decisions.different++;
    diffs.decisions.push({ command: c.command, bundles: c.bundles, cwd: c.cwd, python, node: result.decisions });
  }
  if (outcome(result.decisions, result.guidances) === outcome(python, c.guidances)) counts.outcome.identical++;
  else counts.outcome.different++;

  const want = sortedJson(c.queries.map((q) => ({ e: q.entrypoint, i: q.input })));
  const got = sortedJson(evaluator.queries.map((q) => ({ e: q.entrypoint, i: q.input })));
  if (same(want, got)) counts.input_documents.identical++;
  else {
    counts.input_documents.different++;
    diffs.inputs.push({ command: c.command });
  }
}

timings.sort((a, b) => a - b);
const pct = (p) => Number(timings[Math.min(timings.length - 1, Math.floor(timings.length * p))].toFixed(3));
const summary = {
  node: process.version,
  ...counts,
  bash_rules_ms: { p50: pct(0.5), p95: pct(0.95), p99: pct(0.99), max: pct(1) },
};
console.log(JSON.stringify(summary, null, 1));
writeFileSync(new URL("./out/compare.json", import.meta.url), JSON.stringify({ summary, diffs }, null, 1));
if (verbose) {
  for (const d of diffs.parser) console.log("PARSER", JSON.stringify(d).slice(0, 1500));
  for (const d of diffs.decisions) console.log("DECISION", JSON.stringify(d).slice(0, 800));
}
