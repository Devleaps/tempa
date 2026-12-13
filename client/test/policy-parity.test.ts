// Local evaluation must equal the server (TEMPA-123b): every case of the parity corpora the Python engine is held
// to (api/tests/policy_parity/corpus.json, and command_corpus.json with its reviewed tree-sitter answers, TEMPA-312)
// through the TypeScript parser and the policy module built from api/policy/bundles. Build the module first (from
// api/, opa on the PATH):
//   uv run tests/policy_parity/build_wasm.py ../client/test/.parity/policy.wasm
// Without a module the test skips, unless TEMPA_PARITY_REQUIRED is set (the policy-parity CI job sets it).
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import type { BashEvent } from "../src/policy/evaluate.js";
import { LocalEvaluator, combine } from "../src/policy/evaluate.js";
import { bashParser } from "../src/policy/grammar.js";
import { loadModule } from "../src/policy/opa.js";
import type { ParsedCommand } from "../src/policy/parser.js";
import { ParseError, parseCommand } from "../src/policy/parser.js";

interface Case {
  command: string;
  bundles: string[];
  cwd: string | null;
  workspace_root: string | null;
  home: string | null;
  parsed: ParsedCommand | null;
  decisions: { action: string; reason: string | null }[];
  guidances: string[];
  outcome: { decision: string; reason: string | null };
}

/** A command corpus case: bashlex's answer, and the reviewed tree-sitter answer where they differ. */
interface CommandCase extends Case {
  tree_sitter?: Pick<Case, "parsed" | "decisions" | "guidances" | "outcome"> & { reason: string };
}

const corpus = (name: string): string =>
  fileURLToPath(new URL(`../../api/tests/policy_parity/${name}`, import.meta.url));
const WASM =
  process.env.TEMPA_PARITY_WASM ?? fileURLToPath(new URL("./.parity/policy.wasm", import.meta.url));
const available = existsSync(WASM);

/** Every case with the answer the server gives now (api/tests/policy_parity/command_corpus.py's `expected`). */
function load(): Case[] {
  const cases = JSON.parse(readFileSync(corpus("corpus.json"), "utf8")) as Case[];
  const commands = JSON.parse(readFileSync(corpus("command_corpus.json"), "utf8")) as CommandCase[];
  expect(cases.length).toBeGreaterThanOrEqual(700);
  expect(commands.length).toBeGreaterThanOrEqual(400);
  return [
    ...cases,
    ...commands.map(({ tree_sitter: t, ...c }) =>
      t ? { ...c, parsed: t.parsed, decisions: t.decisions, guidances: t.guidances, outcome: t.outcome } : c,
    ),
  ];
}

function sorted(decisions: { action: string; reason: string | null }[]) {
  return [...decisions].sort((a, b) =>
    a.action === b.action ? ((a.reason ?? "") < (b.reason ?? "") ? -1 : 1) : a.action < b.action ? -1 : 1,
  );
}

function event(c: Case): BashEvent {
  return {
    session_id: "parity",
    source_client: "claude-code",
    tool_name: "Bash",
    command: c.command,
    parameters: { command: c.command },
    enabled_bundles: c.bundles,
    workspace_root: c.workspace_root,
    cwd: c.cwd,
    home: c.home,
  };
}

describe.skipIf(!available && !process.env.TEMPA_PARITY_REQUIRED)("policy parity with the server", () => {
  it("has a module to evaluate", () => {
    expect(available, `no policy module at ${WASM}`).toBe(true);
  });

  it("gives the corpora's trees, decisions, guidances and outcome for every case", async () => {
    const cases = load();
    const parser = await bashParser();
    const evaluator = new LocalEvaluator(await loadModule(new Uint8Array(readFileSync(WASM)), "1.3"), parser);

    const differences: string[] = [];
    const trees: string[] = [];
    for (const c of cases) {
      const outcome = evaluator.bashRules(event(c));
      const actual = {
        decisions: sorted(outcome.decisions),
        guidances: [...outcome.guidances].sort(),
        outcome: combine(outcome),
      };
      for (const key of ["decisions", "guidances", "outcome"] as const) {
        if (JSON.stringify(actual[key]) !== JSON.stringify(c[key])) {
          differences.push(
            `${JSON.stringify(c.command)} ${key}:\n  server: ${JSON.stringify(c[key])}\n  local:  ${JSON.stringify(actual[key])}`,
          );
        }
      }
      let tree: ParsedCommand | null;
      try {
        tree = parseCommand(parser, c.command);
      } catch (err) {
        if (!(err instanceof ParseError)) throw err;
        tree = null;
      }
      if (JSON.stringify(tree) !== JSON.stringify(c.parsed)) trees.push(c.command);
    }
    expect(differences, differences.slice(0, 10).join("\n")).toEqual([]);
    // Every tree is the server's, field for field; a new difference fails here first.
    expect(trees).toEqual([]);
  });
});
