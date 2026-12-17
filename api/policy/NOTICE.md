# Origin

`api/policy/` is a copy of [Devleaps/agent-policies-server](https://github.com/Devleaps/agent-policies-server)
at commit `db0f739e7875e3f8821aac0c87ea443a62af2917` (master, "Compile policies once and evaluate off the
event loop (#82)"), recorded in `.upstream-sha`. The upstream repository was not changed.

Upstream is copyright Devleaps B.V. and licensed under the EUPL-1.2, the same licence as this copy
([Devleaps/agent-policies-server#83](https://github.com/Devleaps/agent-policies-server/pull/83) added its `LICENSE`).

| Here | Upstream |
|------|----------|
| `evaluation/`, `guidance/`, `server/`, `config.py`, `main.py` | `src/` |
| `bundles/` | `policies/` (Rego bundles: universal, python_uv, python_pip, helpers, demo_bundles) |
| `tests/` | `tests/` (all of them, run as part of the api test suite) |

The copy keeps upstream's code style and is excluded from ruff and strict mypy.

## Changes made in the copy

All marked with a `tempa:` comment.

1. Imports renamed from `src.` to `policy.` (and `tests.` to `policy.tests.`).
2. `evaluation/rego.py`: `RegoEvaluator`'s default policy directory is the copied `bundles/`, relative to the
   package, instead of `./policies` in the working directory.
3. `evaluation/handlers.py`: upstream compiles one module-level evaluator at import. Tempa evaluates the
   bundles of the caller's config version, so the handlers look the evaluator up per call
   (`get_evaluator()`, set per request with `using_evaluator(...)`); the default is the copied bundles, and
   the module attribute `rego_evaluator` still resolves to it.
4. `tests/evaluation/test_guidance_activation.py`, `tests/evaluation/test_rego_bundle.py`: build the
   evaluator with the package-relative default instead of `"policies"`.
5. `__init__.py` added so the package and its tests import as `policy.*`.
6. `bundles/` compile with OPA (`opa build -t wasm`, TEMPA-123): `universal/file_operations.rego` no longer
   declares an unused `every` key, `universal/vale.rego` imports `data.helpers` itself (OPA scopes imports per
   file; regopy resolved it through another file), and every `decisions`, `guidances` and
   `guidance_activations` rule is written `rules contains x if` (a set) instead of `rules[x] if` (in Rego v1 an
   object keyed by the element). Not marked per line.
7. `evaluation/rego.py`: reads a rule set in both forms (`_set_as_object`), in the same order, so tenant
   bundles written either way give the same decisions and reasons.
8. `evaluation/rego.py` fails closed (#603), where upstream fails open:
   - a rule set that fails to evaluate (`output.ok()` false, such as a conflict) raises instead of reading as
     "no rule matched";
   - a bundle that errors denies a shell command (upstream asks) and a file edit (upstream drops the error, so
     the edit has no decision);
   - `_fetch_pypi_metadata` returns None only for a package PyPI does not know (a 404); when PyPI cannot answer
     (network error, timeout, another status) it raises `PyPILookupError`. The command's input then has
     `pypi_metadata: null` (absent still means not on PyPI), no rule's allow counts, and a deny with
     `pypi_unreachable_reason` comes after the rules' own decisions. The CLI's local evaluator gives the same
     answer for `uv add` and `pip install` (`client/src/policy/evaluate.ts`).
   - PyPI lookups go through one pooled `httpx.Client` (`_pypi_get`) and a cache of each package's first
     release (`PyPICache`: a day for a known package, five minutes for one PyPI does not know, never a failed
     lookup), where upstream downloads the package's whole release history on every decision. The age is still
     counted from today on every read.
9. `bundles/`: every decision rule (`decisions`, `guidances`, `guidance_activations`) carries an OPA
   `# METADATA` annotation with a title, a description and `custom.decision` (and `custom.reason` where the
   text the developer sees is not a string literal), for the evidence report's appendix (#677,
   `tempa_config/rule_metadata.py`). Comments only: the rules and their decisions are upstream's. Not marked
   per line; `tests/test_rule_metadata.py` fails on a rule without one.

10. `evaluation/parser.py` parses with tree-sitter-bash (`tree-sitter` and `tree-sitter-bash`, both MIT)
    instead of bashlex (GPLv3+), so no GPL code is left in the API (TEMPA-312, #704). It is a port of the CLI's
    parser (`client/src/policy/parser.ts`) and gives the same `ParsedCommand` tree, field for field, as the
    bashlex version did: `ParsedCommand`, `BashCommandParser.parse` and `ParseError` are unchanged, so the
    evaluator and the Rego input are too. It works around tree-sitter-bash where it reads the shell differently
    (here-documents are cut out before parsing; `a && b > f` and `a && b 2>/dev/null | c` give the redirect
    to b; `[ -f ~/x ]` is one word ~/x; `$'…'` is an unknown value) and keeps bashlex's refusals that a more
    exact reading would make more permissive (`&&`, `||` and `&` inside `$(…)` and `<(…)`, `;;` outside
    `case`, `select`), so no decision got more permissive. Where it reads more than bashlex could (`[[ ]]`,
    arrays, `time`, `coproc`, a comment alone) the decision is the same or stricter. Rewritten as a whole
    rather than marked per line; the `tempa:` comments in it mark Tempa's own choices. `evaluation/rego.py`
    and `evaluation/handlers.py` only had comments naming bashlex updated. The parity corpora in
    `api/tests/policy_parity/` (`corpus.json` from the policy tests, `command_corpus.json` with 457 commands
    recorded under bashlex and the reviewed differences) hold the parser to bashlex's answers.

## Updating

Clone upstream, then rerun the copy script used for this port (it rewrites the imports), re-apply the ten
changes above (keep this `evaluation/parser.py` rather than upstream's bashlex one, and port upstream's parser
changes onto it) and run `uv run pytest policy/tests tests/policy_parity`. Production bundles come from each tenant's config repo
(`policies/<bundle>/`), not from `bundles/`; the copies here are the test fixtures for the engine.
