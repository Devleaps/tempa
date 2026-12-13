# Spike: local Rego evaluation in the CLI through WASM, with a Node shell parser (TEMPA-122)

Status: done · Date: 2026-11-01 · Story: [TEMPA-122](../backlog/stories/TEMPA-122-spike-local-rego-evaluation.md) ·
Epic: [TEMPA-E12](../backlog/EPIC-E12.md) · Harness: [`local-rego/`](local-rego/)

## Question

TEMPA-E12 decided that guardrails are evaluated on the laptop from WebAssembly, with `POST /v1/decide` as the
fallback and for explain. Before building that (TEMPA-123): do the Rego bundles compile to WASM, does Node give
the same decisions as the Python server, which Node shell parser can stand in for the Python one (bashlex), what
does it cost per hook call, how do bundles reach the laptop, and is it a go?

## Answer in short

- **The bundles compile to WASM with two one-line fixes** (OPA 1.22.0). Neither is a WASM limitation: one is a
  Rego v1 compile error regopy lets through, the other an import regopy resolves across files. Only two built-ins
  run on the host: `sprintf` (in the SDK) and `regex.find_n` (missing from the SDK, four lines of JS).
- **Identical decisions.** On 792 cases recorded from the policy test suites, all 2158 Rego queries return the
  same result in Node (`@open-policy-agent/opa-wasm`) as in regopy, and the full Node pipeline (parser port +
  evaluation port + WASM) gives the same decisions and guidances as `evaluate_bash_rules` in **792 of 792 cases**.
- **Parser: tree-sitter-bash (WASM), with a port of `parser.py` on top.** It is the only maintained candidate
  with a usable AST. Same tree as bashlex in 774 of 778 comparable cases; the 4 differences are bashlex bugs or
  constructs bashlex cannot parse, and none changes a decision. It needs three workarounds for tree-sitter-bash
  bugs (here-documents, redirect binding, `$'…'`), and the first port without them allowed two commands the server
  denies. A shared parity corpus in CI is not optional.
- **Latency: a warm decision costs 0.2 ms, a cold one about 30 ms.** Per hook process (Node 20, M2 Max) local
  evaluation adds ~27 ms over today's hook fast path (52 → 80 ms p50), after a fix for a 75 ms exit stall
  (`--liftoff-only`). Today's hook is already above 30 ms before it does anything, so the E12 target "p95 < 30 ms"
  can only be met by a resident warm evaluator (or measured as decision time). Size: 2.2 MB on disk, 463 KB
  gzip (WASM policy 461 KB, parser 1.57 MB, JS 193 KB).
- **Delivery:** the server compiles one `policy.wasm` per config version, puts its sha256 in the signed profile,
  and serves it content-addressed. The CLI fetches and verifies it at SessionStart and falls back to
  `/v1/decide` whenever the module is missing, stale, fails to load, or the command needs server-side data.
- **Recommendation: go for TEMPA-123**, with the parity corpus, the tree-sitter workarounds and the resident
  evaluator as explicit stories (see [Recommendation](#6-recommendation-for-tempa-123)).

## Setup

| What | Version |
|------|---------|
| OPA | 1.22.0 (`brew install opa`; `opa version` reports "WebAssembly: unavailable", which only concerns `opa eval -t wasm`, not `opa build -t wasm`) |
| Node | 20.20.2 (`npx -y node@20`), and 22.9.0 for comparison |
| `@open-policy-agent/opa-wasm` | 1.10.0 (latest, 2024-11) |
| Parsers | `web-tree-sitter` 0.27.1 + `tree-sitter-bash` 0.25.1, `mvdan-sh` 0.10.1, `sh-syntax` 0.7.0, `bash-parser` 0.5.0, `shell-quote` 1.12.0 |
| Bundler | esbuild 0.28.2 |
| Machine | Apple M2 Max, macOS, darwin/arm64 |
| Python side | `api/` as on `main` (regopy, bashlex), bundles `api/policy/bundles` (upstream `db0f739`) |

**The sample.** A pytest plugin (`local-rego/py/record_plugin.py`) wraps `BashCommandParser.parse` and
`RegoEvaluator.evaluate` while `api/policy/tests` and `api/tests/test_policy_engine.py` run (864 passed), and
records every distinct (command, bundles, cwd, workspace root, home): **792 cases, 743 distinct commands**,
including the parser's own tests and 16 commands bashlex rejects. `py/dump_cases.py` then records what Python
computes for each: the parsed tree, every Rego query (entrypoint, input document, result) and the final decisions
and guidances. PyPI enrichment is switched off on both sides so nothing depends on the network.

**Commands** (all from `docs/spikes/local-rego/`; `api` commands from the repo root):

```sh
npm install                                   # harness deps; not in the pnpm workspace
./build.sh                                    # copy + patch bundles, opa check, opa build -t wasm
PYTHONPATH=../docs/spikes/local-rego/py uv run --directory api pytest -q -p record_plugin policy/tests tests/test_policy_engine.py
PYTHONPATH=../docs/spikes/local-rego/py uv run --directory api ../docs/spikes/local-rego/py/dump_cases.py
npx -y node@20 compare-rego.mjs               # question 2: Rego engine parity on Python's input documents
npx -y node@20 compare.mjs --verbose          # questions 2 and 3: parser and end-to-end parity
npx -y node@20 survey-parsers.mjs             # question 3: all parser candidates
npx -y node@20 bench.mjs 40                   # question 4: bundle size and per-process latency (needs pnpm build for the baseline)
```

Results of the last run are in [`local-rego/results/`](local-rego/results/).

## 1. Do the bundles compile with `opa build -t wasm` unchanged?

Almost. `opa check api/policy/bundles` and `opa build -t wasm` stop on three errors in two files:

```
universal/file_operations.rego:30: rego_compile_error: declared var key unused
universal/vale.rego:22: rego_type_error: undefined function helpers.is_safe_path
universal/vale.rego:33: rego_type_error: undefined function helpers.is_safe_path
```

| Problem | Why regopy accepts it | Change |
|---------|-----------------------|--------|
| `every key, value in input.parsed.options` never uses `key` | rego-cpp does not enforce the Rego v1 unused-variable check | `every _, value in …` |
| `vale.rego` calls `helpers.is_safe_path` without `import data.helpers` | rego-cpp resolves the import from another file of package `universal`; OPA scopes imports per file | add `import data.helpers` |

`build.sh` applies both to a copy and compiles one module with seven entrypoints (`universal/decisions`,
`universal/guidances`, `universal/guidance_activations`, `python_uv/decisions`,
`python_uv/guidance_activations`, `python_pip/decisions`, `demo_bundles/decisions`). Result:
**`policy.wasm` 460,818 bytes, 138 KB gzip.** `-O=2` makes it larger (807 KB), so the default is right.

No built-in or pattern blocks WASM. What to know:

- **Host built-ins.** The module imports two built-ins from the host: `sprintf` (implemented in JS by the SDK,
  with `sprintf-js`, so `%v` formatting can differ from Go's on odd values) and `regex.find_n` (used by
  `universal/utilities.rego` and `python_pip/pip_install.rego`). The SDK does not implement `regex.find_n` and
  evaluation throws `not implemented: built-in function 15: regex.find_n`; a custom built-in passed to
  `loadPolicy` fixes it ([`opa.mjs`](local-rego/opa.mjs)). JS `RegExp` is close enough to RE2 for these patterns,
  not in general. `regex.match`, `startswith`, `split`, `trim`, `array.slice`, `to_number` and the rest are
  compiled into the module.
- **`decisions[decision] if { … }` is not a set in Rego v1.** It means `decisions[decision] := true`, an object
  keyed by the decision. regopy reads it the same way (that is why `rego.py` iterates `{"<json>": true}`), so
  results agree, but the bundles should say what they mean: `decisions contains decision if { … }` (246 rules,
  mechanical). Both engines return the elements then as a plain array.
- **The config validator compiles with regopy** (`api/tempa_config/rego.py`), which accepts code OPA rejects.
  Once policies ship as WASM, `opa check` (better: the actual `opa build -t wasm`) must run in config validation,
  or a tenant can sync a bundle the CLI cannot load.
- Production bundles come from each tenant's config repo (`policies/<bundle>/`), not from `api/policy/bundles`;
  the copies here are the engine's fixtures. The fixes above go upstream and into the Devleaps config repo.

## 2. Does `@open-policy-agent/opa-wasm` give the same decisions as the Python server in Node 20?

Yes, measured at two levels.

**Rego engine only** ([`compare-rego.mjs`](local-rego/compare-rego.mjs)): every Rego query the Python server ran
for the 792 cases, with Python's own input document, evaluated with `policy.wasm`.

| Queries | Identical | Different | Per query p50 / p95 / p99 | Module load |
|---------|-----------|-----------|---------------------------|-------------|
| 2158 | **2158** | 0 | 0.012 / 0.043 / 0.35 ms | 12 ms |

**End to end** ([`compare.mjs`](local-rego/compare.mjs)): the command goes through the Node parser port
([`parser.mjs`](local-rego/parser.mjs)), the port of `rego.py`'s orchestration (chains, pipes, `cd` tracking,
path resolution, input documents; [`evaluate.mjs`](local-rego/evaluate.mjs)) and `policy.wasm`, and the result is
compared with Python's `evaluate_bash_rules`.

| Cases | Same decisions and guidances | Same outcome (deny > ask > guidance > allow > defer) | Same input documents | Node `bash_rules` p50 / p95 (warm) | Python `evaluate_bash_rules` p50 / p95 |
|-------|------------------------------|---------------------------------------------------|-----------------------|-----------------------------------|----------------------------------------|
| 792 | **792** | **792** | 789 (3 differ through the parser differences below, without changing a decision) | 0.067 / 0.36 ms | 1.11 / 3.10 ms |

Not covered by WASM, and so still server-side or to be ported:

- **PyPI enrichment.** `uv add` and `pip install` fetch the package's first release from pypi.org before
  evaluation (`input.pypi_metadata`, the 365-day age rule). Locally that is a network call in the hook; send these
  commands to `/v1/decide`, or fetch from the CLI with a short timeout and a cache.
- **File-edit guidance** (PostToolUse): `comment_ratio`, `mid_code_import`, `license` and the others are Python
  (`api/policy/guidance/`), activated by Rego. PostToolUse is not on the latency path and fails open by design:
  keep it remote.
- **WebFetch allowlist** (a Python list) and **attribution** (`_attribute`, re-running per bundle for
  `policy_ids`): small ports. MCP decisions are already local (`client/src/hook/rules.ts`).

## 3. Which Node shell parser reproduces the Python parser's `parsed` input?

`api/policy/evaluation/parser.py` is not a thin wrapper: 815 lines on top of bashlex that flatten loops and
conditionals, unroll `for` over literal items, track variables, substitute known values, mark expanded words,
find file-test operands and decide where the working directory is known. Any candidate needs that logic ported
on top of its AST. So each candidate was first checked for a usable AST and acceptance
([`survey-parsers.mjs`](local-rego/survey-parsers.mjs)), and the port was done once, on the best one.

| Candidate | AST usable for the port | Parses (of 743) | Where bashlex parses (of 727) | Init | Parse p50 / p95 | Notes |
|-----------|-------------------------|-----------------|-------------------------------|------|-----------------|-------|
| **tree-sitter-bash 0.25.1** (WASM, `web-tree-sitter` 0.27.1) | yes: typed nodes, fields, byte offsets | 738 | 726 | 11 ms | 0.013 / 0.037 ms | maintained (tree-sitter org); error-tolerant, so any ERROR/MISSING node must count as a parse error; bugs below |
| mvdan-sh 0.10.1 (GopherJS build of `mvdan.cc/sh`) | yes: the Go AST | 739 | 727 | 40 ms | 0.059 / 0.217 ms | the most faithful bash parser, but this npm build is deprecated (mvdan/sh#1145) and frozen |
| sh-syntax 0.7.0 (`mvdan.cc/sh` as Go WASM) | **no**: every `Stmt.Cmd` comes back with only `Pos`/`End` | (1) | (0) | 18 ms | 3.9 / 5.1 ms | built for prettier-plugin-sh (printing), not for reading the AST |
| bash-parser 0.5.0 | partly (POSIX AST) | 716 | 704 | 39 ms | 0.137 / 0.409 ms | unmaintained since 2017; no process substitution, crashes on `$'…'` |
| shell-quote 1.12.0 | no: a tokenizer | 743 | 727 | 2 ms | 0.005 / 0.012 ms | no structure (no lists, subshells, loops, here-documents); unusable for this |

A self-built `mvdan.cc/sh` → WASM module (Go or TinyGo, with the `syntax/typedjson` encoder) was not tried: no
Go toolchain here, and Go's WASM runtime adds megabytes and its own start-up cost. It is the alternative if
tree-sitter-bash proves too buggy.

**Fidelity of the tree-sitter port** ([`compare.mjs`](local-rego/compare.mjs), field for field against
`ParsedCommand` minus `original` and `pos`):

| Same tree | Both reject | Only bashlex rejects | Only Node rejects | Different tree |
|-----------|-------------|----------------------|-------------------|----------------|
| 774 | 14 | 2 | 0 | 2 |

The remaining differences, none of which changes a decision:

- `diff <(cmd1 && cmd2)` and `diff <(cmd1 || cmd2)`: bashlex fails on a list inside `<(…)` (so Python gives no
  decision); tree-sitter parses them.
- `--filter='metric.type="x"'`: bashlex drops the double quotes inside single quotes (`metric.type=x`, a bashlex
  bug); the port keeps them.
- `a && b 2>/dev/null | c; …`: tree-sitter-bash groups `(a && b 2>/dev/null) | c` where bash pipes only `b`.
  Every command is still evaluated, but `cd` tracking could differ in such a chain. Not fixed in the spike.

**Gaps the port had to close**, found by the corpus. The first run of the port was 765 identical trees and 8
different decisions, two of them unsafe:

| Gap | Effect before the fix | Workaround in `parser.mjs` |
|-----|-----------------------|----------------------------|
| tree-sitter-bash mis-parses a here-document followed by a redirect, a pipe or `&&` on the same line: the body ends up as redirect targets or a command substitution, or the tree has an ERROR | `cat << EOF > /etc/profile` lost its `> /etc/profile` (the deny for the redirect was missing); escaped `\$(…)` in a body was rejected | cut the bodies out as the shell reads them (and check them for `$(`/backticks, as `parser.py` does), leave a placeholder redirect `< __HEREDOC_n__` |
| `a && b > f` is parsed as `(a && b) > f` | the redirect deny for `cd /etc && echo x > hosts` was missing | give the redirect to the rightmost command, as bash does |
| `$'…'` (ANSI-C quoting) is a plain string to tree-sitter | **`cat $'\x2fetc/passwd'` was allowed** (Python denies it: bashlex treats `$'…'` as an unknown expansion) | treat `$'…'` as an expansion with an unknown value |
| bashlex sees `$R` inside single quotes as an expansion (a bashlex quirk that makes it stricter) | **`R=src; cat '$R'/x` was allowed** where Python denies | copied the quirk |
| tree-sitter keeps quotes and backslashes in word text | wrong values everywhere | own quote removal that keeps `$(…)`, `${…}` verbatim like bashlex |

The lesson for TEMPA-123: two parsers that disagree turn into allow-where-the-server-denies. The recorded corpus
(and every new policy test) must run through both sides in CI, and the client must keep the server's contract
that anything it cannot parse gets no policy decision.

Port size: `parser.mjs` ~690 lines and `evaluate.mjs` ~260 lines of untyped JS, against 815 + ~500 lines of
Python.

## 4. Latency and size

**Size of what would ship** (esbuild bundle of [`hook-entry.mjs`](local-rego/hook-entry.mjs): parser port,
evaluator port, opa-wasm SDK and web-tree-sitter, minified):

| File | Bytes | gzip -9 |
|------|-------|---------|
| JS (ports, SDK, web-tree-sitter) | 192,750 | 57,050 |
| `policy.wasm` (per config version, downloaded) | 460,818 | 138,111 |
| `tree-sitter-bash.wasm` (grammar, ships with the CLI) | 1,358,224 | 184,676 |
| `web-tree-sitter.wasm` (runtime, ships with the CLI) | 210,415 | 83,436 |
| **Total** | **2,222,207** | **463,273** |

For scale: today's CLI bundle (`client/dist/tempa.js`) is 857 KB.

**Per hook call.** Hooks run as a fresh process per event, so cold start is what counts.
[`bench.mjs`](local-rego/bench.mjs) times 40 runs per variant, wall clock from spawn to exit:

| Wall clock p50 / p95 (ms) | Node 20.20.2 | Node 22.9.0 |
|---------------------------|--------------|-------------|
| Empty `node -e 0` | 22.8 / 26.4 | 41.4 / 43.8 |
| Today's `tempa hook` on its read-only fast path (no files, no network) | 52.5 / 56.6 | 75.7 / 79.1 |
| Hook process with a local decision (`cd src && ls -la \| grep foo && cat README.md > out.txt`, 4 segments, 2 bundles) | **79.5 / 112.1** | 98.1 / 104.1 |
| Same, without `--liftoff-only` | 152.3 / 179.9 | 407.3 / 432.1 |
| Warm decision in a long-lived process | **0.21** | 0.20 |

Inside the cold process (`performance.now()` since process start, single runs): bundle imported at ~21–24 ms,
WASM policy and parser loaded at ~40–59 ms, first decision at ~52–72 ms. So loading costs ~18–35 ms and the
first decision ~10–13 ms (cold code); every later one ~0.2 ms.

**The exit stall.** Without a flag, the process answers at ~62 ms and exits at ~137 ms: V8 waits at exit for the
background TurboFan tier-up of `tree-sitter-bash.wasm`, which starts on the first parse (`process.exit(0)` and
`process.reallyExit(0)` do not help; Claude Code waits for the hook process to exit). `--liftoff-only` (set from
code with `v8.setFlagsFromString` before any WASM compiles) removes it; the Liftoff code is fast enough for one
decision. A long-lived process should keep the default tiers.

**Against the E12 target** ("p95 hook overhead under 30 ms"): the hook process costs 52 ms before Tempa does
anything, so the target cannot be met per process on Node. Local evaluation adds ~27 ms to that fast path,
instead of a TLS connection and a round trip to the control plane (not measured here; it is a new HTTPS
connection per hook process, plus the server's 1–3 ms). Options to reach the target, for TEMPA-123:

1. **A resident warm evaluator**: the hook asks a long-lived local process over a Unix socket (0.2 ms per
   decision plus IPC). The `tempa mcp` proxy already lives for the whole Claude Code session; a small daemon
   started at SessionStart would work for harnesses without it.
2. **Load less per call**: the parser only for shell tools, the policy module only when the tool kind has rules.
3. **Measure decision time**, not process time, if the target was meant that way.
4. A compiled binary (`bun build --compile`, TEMPA-003) changes start-up but not the WASM compile cost; not
   measured.

## 5. Delivery, verification and fallback

**Build.** On config sync the server compiles each config version's bundles into one `policy.wasm` (all bundles,
one entrypoint per rule set; the profile's `enabled_bundles` select at runtime, as now) with a pinned `opa`
binary, and stores it content-addressed by sha256. The same build runs in config validation, so a version that
does not compile to WASM is rejected before it is published (question 1).

**Profile.** The signed profile names the module, so its hash is covered by the existing Ed25519 signature
(`docs/profiles.md`):

```json
"policies": {
  "bundles": [...],
  "default_decision": "ask",
  "wasm": { "sha256": "…", "size": 460818, "abi": "1.3", "opa": "1.22.0", "entrypoints": ["universal/decisions", "…"] }
}
```

**Download and cache.** `GET /v1/policies/<sha256>.wasm` (device token; immutable, `Cache-Control: immutable`).
The CLI fetches it during SessionStart sync (which already has a 3 s budget), never in PreToolUse, verifies the
sha256 before an atomic write to `~/.tempa/cache/policies/<sha256>.wasm` (mode 0600), keeps the modules of the
cached profiles and prunes the rest. The parser, the opa-wasm runtime and the custom built-ins ship inside the
CLI bundle and plugin, versioned with the CLI; the profile's `abi` tells an old CLI that it cannot load a module.

**When the CLI evaluates locally:** a valid cached profile (signature checks, not expired) **and** a module on
disk whose sha256 matches the profile **and** an `abi` the CLI supports **and** the module loads.

**When it falls back to `/v1/decide`:**

| Situation | Local behaviour |
|-----------|-----------------|
| No module, hash mismatch, unknown `abi`, load or evaluation error | `/v1/decide` (and report the failure in telemetry) |
| Profile refreshed to a newer version whose module is not downloaded yet (stale) | `/v1/decide` until the download finishes; never evaluate the old module against the new profile |
| Command needs server-side data (`uv add`, `pip install`: PyPI age) | `/v1/decide` |
| Command does not parse | same as the server today: no policy decision, so the profile's `default_decision` (local) |
| Explain, admin "why", PostToolUse guidance | `/v1/decide` (unchanged) |
| Control plane unreachable and no usable module | today's offline rules (`offline.allow_tools`, `offline.default_decision`) |
| Control plane unreachable, module present | **full local decisions until `expires_at`**: offline becomes much stronger than today |

Every local decision is still a `policy.decision` event (already spooled and flushed by the CLI), with a new
attribute `source: local | remote` and the module hash, so the audit trail and the "< 5% reach /v1/decide" KPI
can be measured. A tenant setting (`policies.local_evaluation`) turns it off. Local evaluation does not weaken
the trust model: the developer controls the laptop and the hook either way; the signed profile pins which
policy runs.

## 6. Recommendation for TEMPA-123

**Go.** Rego through WASM is a solved problem: two trivial bundle fixes, one custom built-in, identical results
and 0.2 ms warm decisions. The real work and the real risk are in the shell parser and the orchestration around
the Rego, which have to stay in lockstep with the server's.

**Parser: tree-sitter-bash** (WASM grammar + `web-tree-sitter`), with the port of `parser.py` and the workarounds
above. Alternative if its bugs keep coming: `mvdan.cc/sh` compiled to WASM by us.

**Story breakdown** (TEMPA-123 is L; this splits it):

| Story | Size |
|-------|------|
| Bundle hygiene: `contains` for the 246 multi-value rules, the two fixes, `opa check`/`opa build -t wasm` in `tempa_config` validation, upstream to agent-policies | S |
| Server: compile each config version to `policy.wasm`, store and serve content-addressed, sha256 and `abi` in the signed profile | M |
| CLI: shell parser port on tree-sitter-bash, in TypeScript, with the heredoc/redirect/ANSI-C workarounds | L |
| Parity corpus: the recorded cases (and every new policy test) as a golden file run by both Python and Node in CI; any decision difference fails the build | S |
| CLI: local evaluator (orchestration port, opa-wasm, custom built-ins, attribution), fallback rules, `source` in decision telemetry | M |
| CLI: fetch, verify, cache and prune modules at SessionStart | S |
| Resident warm evaluator (socket to a session-long process) and the p95 measurement against the E12 target | M |

**Risks**

- **Two parsers drift.** bashlex on the server and tree-sitter on the laptop will disagree on new constructs, and a
  disagreement can be an allow the server would deny. The corpus in CI catches what it contains. The lasting fix
  is one parser for both: run the same tree-sitter grammar and port on the server (py-tree-sitter) and retire
  bashlex.
- **tree-sitter-bash bugs** (here-documents, redirect binding, `&&` and `|` precedence) need workarounds outside
  the grammar; pin the grammar version and rerun the corpus on every bump.
- **Cold start** of ~27 ms per hook on top of Node's own start-up; the E12 p95 target needs a resident
  evaluator. Node 20 needs `--liftoff-only` or it stalls ~75 ms at exit; the V8 behaviour differs between Node
  versions (Node 22 is slower at start and much worse without the flag), so measure per supported Node version.
- **Host built-ins** (`sprintf`, `regex.find_n`) run JS, not Go: formatting and regex semantics can differ from
  OPA's and regopy's on edge cases. Prefer built-ins compiled into the module when writing new policies, and
  list the allowed host built-ins in config validation.
- **Size**: +2.2 MB (463 KB gzip) in the plugin, most of it the bash grammar.
- **Not local**: PyPI enrichment and PostToolUse guidance stay on the server.
- **`@open-policy-agent/opa-wasm`** has had no release since 2024-11; it is small (one file plus built-ins) and
  could be vendored.
