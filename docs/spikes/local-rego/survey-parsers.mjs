// TEMPA-122 spike, question 3: which Node shell parsers can even read the commands the policy tests use?
// Acceptance (parses without error), where Python's bashlex accepted it, init and parse time per candidate.
// The full ParsedCommand port (fidelity) is only done for tree-sitter-bash: see compare.mjs.
// Usage: node survey-parsers.mjs
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { performance } from "node:perf_hooks";

const require = createRequire(import.meta.url);
const cases = JSON.parse(readFileSync(new URL("./out/cases.json", import.meta.url), "utf8"));
const commands = [...new Map(cases.map((c) => [c.command, c])).values()];

const PROBES = {
  process_substitution: "diff <(ls a) <(ls b)",
  command_substitution: "cat $(echo x)",
  heredoc_then_redirect: "cat << EOF > out.txt\ntext\nEOF",
  for_loop: "for f in a b; do cat $f; done",
  ansi_c_string: "cat $'\\x2fetc/passwd'",
  redirect_after_and: "cd /etc && echo x > hosts",
  double_bracket: "[[ -f x ]] && cat x",
};

async function candidate(name, setup, parseOne) {
  const t0 = performance.now();
  const state = await setup();
  const initMs = performance.now() - t0;
  let accepted = 0;
  let acceptedWherePythonParsed = 0;
  const times = [];
  for (const c of commands) {
    const start = performance.now();
    let ok = true;
    try {
      await parseOne(state, c.command);
    } catch {
      ok = false;
    }
    times.push(performance.now() - start);
    if (ok) accepted++;
    if (ok && !c.parse_error) acceptedWherePythonParsed++;
  }
  const probes = {};
  for (const [probe, command] of Object.entries(PROBES)) {
    try {
      await parseOne(state, command);
      probes[probe] = "ok";
    } catch (err) {
      probes[probe] = `error: ${String(err.message ?? err).slice(0, 60)}`;
    }
  }
  times.sort((a, b) => a - b);
  return {
    name,
    init_ms: Number(initMs.toFixed(1)),
    accepted: `${accepted}/${commands.length}`,
    accepted_where_bashlex_parsed: `${acceptedWherePythonParsed}/${commands.filter((c) => !c.parse_error).length}`,
    parse_ms_p50: Number(times[Math.floor(times.length / 2)].toFixed(3)),
    parse_ms_p95: Number(times[Math.floor(times.length * 0.95)].toFixed(3)),
    probes,
  };
}

const results = [];

results.push(
  await candidate(
    "tree-sitter-bash 0.25.1 + web-tree-sitter 0.27.1",
    async () => {
      const { Parser, Language } = await import("web-tree-sitter");
      await Parser.init();
      const lang = await Language.load(readFileSync(require.resolve("tree-sitter-bash/tree-sitter-bash.wasm")));
      const p = new Parser();
      p.setLanguage(lang);
      return p;
    },
    (p, command) => {
      const tree = p.parse(command);
      const bad = tree.rootNode.hasError;
      tree.delete();
      if (bad) throw new Error("syntax error node");
    },
  ),
);

results.push(
  await candidate(
    "mvdan-sh 0.10.1 (GopherJS build of mvdan/sh, deprecated)",
    async () => require("mvdan-sh").syntax,
    (syntax, command) => syntax.NewParser().Parse(command, ""),
  ),
);

results.push(
  await candidate(
    "sh-syntax 0.7.0 (mvdan/sh as Go WASM)",
    async () => (await import("sh-syntax")).parse,
    async (parse, command) => {
      const file = await parse(command);
      // The AST it returns keeps only Pos and End of every Stmt.Cmd: no command structure to port onto
      const empty = (s) => !s.Cmd || Object.keys(s.Cmd).every((k) => k === "Pos" || k === "End");
      if (file.Stmts.some(empty)) throw new Error("Stmt.Cmd has only Pos/End");
    },
  ),
);

results.push(
  await candidate(
    "bash-parser 0.5.0",
    async () => require("bash-parser"),
    (parse, command) => parse(command, { mode: "bash" }),
  ),
);

results.push(
  await candidate(
    "shell-quote 1.12.0 (tokenizer only)",
    async () => require("shell-quote"),
    (sq, command) => sq.parse(command),
  ),
);

console.log(JSON.stringify(results, null, 1));
