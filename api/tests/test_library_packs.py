"""The starter packs under library/packs/ (TEMPA-119) stay valid, publishable and free of one organisation's
names. Their policy bundles are tested in test_library_policies.py."""

import os
import subprocess
from pathlib import Path

import pytest

from tempa_api.services.config_store import bundle_from_dir
from tempa_api.services.library import bundle_from_archive, validate_bundle
from tempa_config import wasm
from tempa_config.__main__ import main
from tempa_config.loader import Loader
from tempa_config.pack import PackModel, load_and_validate_pack

LIBRARY = Path(__file__).parents[2] / "library"
PACKS = sorted(p for p in (LIBRARY / "packs").iterdir() if p.is_dir())
# The public list, plus words the maintainers keep out of this repository (their internal systems' names):
# `TEMPA_LIBRARY_FORBID`, separated by spaces or commas, which CI sets from a repository variable.
FORBIDDEN = (LIBRARY / "forbidden-words.txt").read_text().split() + os.environ.get(
    "TEMPA_LIBRARY_FORBID", ""
).replace(",", " ").split()
BUILT_IN_BUNDLES = Path(__file__).parents[1] / "policy" / "bundles"
TYPICAL_CONFIG = Path(__file__).parent / "fixtures" / "config" / "valid"

# Asset names share one namespace with the tenant's own (TEMPA-118): every pack prefixes its assets.
PREFIXES = {
    "tempa-baseline": "baseline",
    "python-fastapi": "py",
    "typescript-nextjs": "ts",
    "java-spring": "java",
    "terraform": "tf",
}

needs_opa = pytest.mark.skipif(wasm.opa_binary() is None, reason="no opa binary (CI has one)")


def load(path: Path) -> PackModel:
    pack, issues = load_and_validate_pack(path, FORBIDDEN)
    assert pack is not None, [str(i) for i in issues]
    return pack


def names(pack: PackModel) -> set[str]:
    return {name for kind in pack.assets().values() for name in kind}


def test_the_five_starter_packs_are_there() -> None:
    assert {p.name for p in PACKS} == set(PREFIXES)


def test_the_forbid_list_names_the_source_organisation() -> None:
    assert "devleaps" in FORBIDDEN


@pytest.mark.parametrize("path", PACKS, ids=lambda p: p.name)
def test_pack_is_valid_without_warnings(path: Path) -> None:
    """Valid with the forbid list, and with OPA on the PATH also without the WebAssembly build warning."""
    pack, issues = load_and_validate_pack(path, FORBIDDEN)
    assert [str(i) for i in issues] == []
    assert pack is not None
    assert pack.manifest.id == path.name
    assert pack.manifest.publisher == "tempa"


@pytest.mark.parametrize("path", PACKS, ids=lambda p: p.name)
def test_pack_has_a_description_changelog_and_defaults(path: Path) -> None:
    manifest = load(path).manifest
    assert len(manifest.description) > 40
    assert manifest.changelog[0].version == manifest.version
    assert manifest.changelog[0].date is not None
    assert manifest.defaults is not None
    settings = manifest.defaults.settings
    assert settings["standards"]["mode"] == "extendable"
    assert sorted(settings["standards"]["add"]) == sorted(manifest.contents.standards)
    if manifest.contents.policies:
        assert settings["policies"] == {"mode": "locked", "bundles": manifest.contents.policies}


@pytest.mark.parametrize("path", PACKS, ids=lambda p: p.name)
def test_asset_names_carry_the_pack_prefix(path: Path) -> None:
    prefix = PREFIXES[path.name]
    pack = load(path)
    for kind, listed in pack.assets().items():
        separator = "_" if kind == "policies" else "-"
        for name in listed:
            assert name.startswith(prefix + separator), f"{kind} {name} in {path.name}"


def test_asset_names_do_not_clash() -> None:
    """Between the packs, with a typical tenant config, and with the bundles tempa-api ships."""
    seen: dict[str, str] = {}
    for path in PACKS:
        for name in names(load(path)):
            assert name not in seen, f"{name} is in {seen.get(name)} and {path.name}"
            seen[name] = path.name
    loader = Loader(TYPICAL_CONFIG)
    typical = {
        *loader.load_markdown_assets("standards"),
        *loader.load_skills(),
        *loader.load_markdown_assets("commands"),
        *loader.load_markdown_assets("agents"),
        *loader.load_policies(),
    }
    built_in = {p.name for p in BUILT_IN_BUNDLES.iterdir() if p.is_dir()}
    assert not set(seen) & (typical | built_in)


@needs_opa
@pytest.mark.parametrize("path", [p for p in PACKS if (p / "policies").is_dir()], ids=lambda p: p.name)
def test_policies_pass_opa_check_strict(path: Path) -> None:
    opa = wasm.opa_binary()
    assert opa is not None
    result = subprocess.run(
        [opa, "check", "--strict", str(path / "policies")], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr


@needs_opa
@pytest.mark.parametrize("path", [p for p in PACKS if (p / "policies").is_dir()], ids=lambda p: p.name)
def test_policies_pass_their_opa_tests(path: Path) -> None:
    """library/tests/<bundle>/*_test.rego: the bundles' own Rego unit tests."""
    opa = wasm.opa_binary()
    assert opa is not None
    for bundle in sorted((path / "policies").iterdir()):
        tests = LIBRARY / "tests" / bundle.name
        assert tests.is_dir(), f"no Rego tests for {bundle.name} in {tests}"
        result = subprocess.run(
            [opa, "test", str(bundle), str(tests)], capture_output=True, text=True, timeout=120
        )
        assert result.returncode == 0, result.stdout + result.stderr


def test_pack_archive_publishes_the_same_pack(tmp_path: Path) -> None:
    """`make library-packs` archives are what the operator publish route reads back, unchanged."""
    out = tmp_path / "dist"
    forbid = [arg for word in FORBIDDEN for arg in ("--forbid", word)]
    assert main(["pack-archive", *map(str, PACKS), "--out", str(out), *forbid]) == 0
    for path in PACKS:
        manifest = load(path).manifest
        archive = out / f"{manifest.id}-{manifest.version}.tar.gz"
        bundle = bundle_from_archive(archive.read_bytes())
        published = validate_bundle(bundle, FORBIDDEN)
        assert published.manifest == manifest
        assert bundle.id == bundle_from_dir(path).id


def test_pack_archive_is_reproducible(tmp_path: Path) -> None:
    path = PACKS[0]
    first, second = tmp_path / "a", tmp_path / "b"
    assert main(["pack-archive", str(path), "--out", str(first)]) == 0
    assert main(["pack-archive", str(path), "--out", str(second)]) == 0
    [one] = list(first.iterdir())
    assert one.read_bytes() == (second / one.name).read_bytes()


def test_pack_archive_refuses_an_invalid_pack(tmp_path: Path) -> None:
    pack = tmp_path / "broken"
    pack.mkdir()
    (pack / "pack.yaml").write_text("id: broken\n")
    assert main(["pack-archive", str(pack), "--out", str(tmp_path / "dist")]) == 1
    assert not (tmp_path / "dist").exists()
