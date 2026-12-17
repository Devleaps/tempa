"""Building Rego bundles to one WebAssembly module with `opa build -t wasm` (TEMPA-123)."""

from pathlib import Path

import pytest

from tempa_config import wasm

BUNDLES = Path(__file__).parents[1] / "policy" / "bundles"

needs_opa = pytest.mark.skipif(wasm.opa_binary() is None, reason="opa is not installed (CI installs it)")


def engine_modules() -> dict[str, str]:
    return {p.relative_to(BUNDLES).as_posix(): p.read_text() for p in sorted(BUNDLES.rglob("*.rego"))}


def test_candidate_entrypoints_cover_every_rule_set_a_package_mentions() -> None:
    modules = {
        "a/x.rego": "package a\n\ndecisions contains d if { d := 1 }\n",
        "a/y.rego": "package a\n\n# guidances come later\n",
        "b/z.rego": "package b.c\n\nguidance_activations contains c if { c := 1 }\n",
        "h/u.rego": "package helpers\n\nis_safe(x) if { x }\n",
    }
    assert wasm.candidate_entrypoints(modules) == [
        "a/decisions",
        "a/guidances",
        "b/c/guidance_activations",
    ]


def test_source_hash_depends_on_modules_and_opa_version() -> None:
    modules = {"a/x.rego": "package a\n"}
    same = wasm.source_hash(dict(modules), "1.22.0")
    assert wasm.source_hash(modules, "1.22.0") == same
    assert wasm.source_hash(modules, "1.23.0") != same
    assert wasm.source_hash({"a/x.rego": "package a\n\n"}, "1.22.0") != same
    assert len(same) == 64


def test_without_opa_the_build_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(wasm.OPA_PATH_ENV, str(tmp_path / "no-opa-here"))
    assert wasm.opa_binary() is None
    with pytest.raises(wasm.OpaUnavailable):
        wasm.build({"a/x.rego": "package a\n"})


def test_abi_of_a_module_without_abi_globals_is_unknown() -> None:
    assert wasm.wasm_abi(b"\0asm\x01\0\0\0") == "unknown"
    with pytest.raises(wasm.WasmBuildError):
        wasm.wasm_abi(b"not wasm")


@needs_opa
def test_engine_bundles_build_with_their_entrypoints() -> None:
    module = wasm.build(engine_modules())
    assert module.wasm[:4] == b"\0asm"
    assert len(module.sha256) == 64
    assert module.abi.startswith("1.")
    assert module.opa != "unknown"
    assert set(module.entrypoints) == {
        "universal/decisions",
        "universal/guidances",
        "universal/guidance_activations",
        "python_uv/decisions",
        "python_uv/guidance_activations",
        "python_pip/decisions",
        "demo_bundles/decisions",
    }


@needs_opa
def test_the_build_is_reproducible() -> None:
    modules = {"a/x.rego": 'package a\n\ndecisions contains d if {\n\td := {"action": "allow"}\n}\n'}
    first = wasm.build(modules, cache=False)
    assert wasm.build(modules, cache=False).sha256 == first.sha256


@needs_opa
def test_a_build_of_the_same_sources_comes_from_memory() -> None:
    modules = {"c/x.rego": 'package c\n\ndecisions contains d if {\n\td := {"action": "ask"}\n}\n'}
    assert wasm.build(modules) is wasm.build(modules)
    assert wasm.build(modules, cache=False) is not wasm.build(modules)


@needs_opa
def test_a_rule_set_named_only_in_a_comment_is_no_entrypoint() -> None:
    modules = {
        "a/x.rego": (
            'package a\n\n# guidances: none yet\ndecisions contains d if {\n\td := {"action": "allow"}\n}\n'
        )
    }
    assert wasm.build(modules).entrypoints == ("a/decisions",)


@needs_opa
def test_what_opa_rejects_is_reported_per_file_and_line() -> None:
    modules = {
        "universal/ok.rego": (
            'package universal\n\ndecisions contains d if {\n\td := {"action": "allow"}\n}\n'
        ),
        "universal/bad.rego": (
            "package universal\n\ndecisions contains d if {\n"
            "\tevery key, value in input.parsed.options {\n\t\tvalue != 1\n\t}\n"
            '\td := {"action": "deny"}\n}\n'
        ),
    }
    with pytest.raises(wasm.WasmBuildError) as raised:
        wasm.build(modules)
    [problem] = raised.value.problems
    assert problem.file == "universal/bad.rego"
    assert problem.line in (4, 5)  # the every, or the body line OPA points at
    assert "key" in problem.message
