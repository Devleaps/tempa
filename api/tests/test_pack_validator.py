"""Library pack format and validator (TEMPA-117): pure, no database."""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from tempa_api.services import config_store
from tempa_config import pack
from tempa_config.__main__ import main
from tempa_config.pack import load_and_validate_pack, semver_key

PACK_FIXTURE = Path(__file__).parent / "fixtures" / "packs" / "python-basics"


@pytest.fixture
def pack_dir(tmp_path: Path) -> Path:
    target = tmp_path / "python-basics"
    shutil.copytree(PACK_FIXTURE, target)
    return target


def errors(root: Path, forbidden: tuple[str, ...] = ()) -> list[str]:
    model, issues = load_and_validate_pack(root, forbidden)
    assert (model is None) == any(i.level == "error" for i in issues)
    return [str(i) for i in issues if i.level == "error"]


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, old
    path.write_text(text.replace(old, new))


def test_the_fixture_pack_is_valid() -> None:
    model, issues = load_and_validate_pack(PACK_FIXTURE)
    assert issues == [] and model is not None
    assert model.manifest.id == "python-basics" and model.manifest.version == "1.1.0"
    assert model.manifest.publisher == "tempa"
    assert model.assets() == {
        "standards": ["python-style"],
        "skills": ["tdd-workflow"],
        "commands": ["review"],
        "agents": ["reviewer"],
        "policies": ["python_uv"],
        "mcp": ["sentry"],
    }
    assert model.skills["tdd-workflow"].files == {
        "checklist.md": (PACK_FIXTURE / "skills/tdd-workflow/checklist.md").read_text()
    }
    sentry = model.mcp["sentry"]
    assert sentry.url == "https://{{sentry_host}}/mcp" and set(sentry.placeholders) == {"sentry_host"}
    assert sentry.credential is not None
    assert [e.version for e in model.manifest.changelog] == ["1.1.0", "1.0.0"]


def test_the_caps_are_the_config_stores() -> None:
    assert (pack.MAX_FILE_BYTES, pack.MAX_PACK_BYTES, pack.MAX_FILES) == (
        config_store.MAX_FILE_BYTES,
        config_store.MAX_BUNDLE_BYTES,
        config_store.MAX_FILES,
    )


Change = Callable[[Path], object]


def _manifest(old: str, new: str) -> Change:
    return lambda root: edit(root / "pack.yaml", old, new)


BAD_MANIFESTS: dict[str, tuple[Change, str]] = {
    "missing": (lambda root: (root / "pack.yaml").unlink(), "pack.yaml is missing"),
    "not yaml": (lambda root: (root / "pack.yaml").write_text("id: [x\n"), "invalid YAML"),
    "bad id": (_manifest("id: python-basics", "id: Python_Basics"), "pack.yaml:1: error: id:"),
    "not semver": (_manifest("version: 1.1.0", "version: '1.1'"), "version:"),
    "unknown key": (_manifest("name: Python basics", "name: Python basics\nowner: me"), "owner: Extra"),
    "changelog lacks the version": (
        _manifest("  - version: 1.1.0\n", "  - version: 1.0.1\n"),
        "the first (newest) entry must be this version, 1.1.0",
    ),
    "no changelog": (_manifest("changelog:", "changelog: []\nold_changelog:"), "changelog"),
    "listed but missing": (
        _manifest("commands: [review]", "commands: [review, deploy]"),
        "'deploy' has no files",
    ),
    "present but not listed": (_manifest("agents: [reviewer]", "agents: []"), "'reviewer' is in the pack"),
    "bad requires": (_manifest("tempa: 0.1.0", "tempa: latest"), "requires.tempa"),
    "default names another asset": (
        _manifest("add: [python-style]", "add: [python-style, nextjs]"),
        "defaults.settings.standards: 'nextjs' is not in the pack's contents",
    ),
    "default unknown setting": (
        _manifest("    mcp: { mode: open, add: [sentry] }", "    colour: { mode: open, value: red }"),
        "unknown setting 'colour'",
    ),
    "default tenant-only setting": (
        _manifest(
            "    mcp: { mode: open, add: [sentry] }",
            "    mcp: { mode: open, add: [sentry] }\n    work_board: { value: { visibility: team } }",
        ),
        "a tenant's own decision",
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_MANIFESTS))
def test_bad_manifests(pack_dir: Path, case: str) -> None:
    change, message = BAD_MANIFESTS[case]
    change(pack_dir)
    found = errors(pack_dir)
    assert found, case
    assert any(message in e for e in found), found


def test_changelog_newest_first(pack_dir: Path) -> None:
    edit(pack_dir / "pack.yaml", "  - version: 1.0.0\n", "  - version: 1.2.0\n")
    assert any("newest version first" in e for e in errors(pack_dir))


def test_semver_order() -> None:
    ordered = [
        "0.9.0",
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-beta",
        "1.0.0-rc.1",
        "1.0.0",
        "1.0.1",
        "1.10.0",
    ]
    assert sorted(ordered, key=semver_key) == ordered
    with pytest.raises(ValueError):
        semver_key("v1")


def test_asset_validators_are_the_config_repos(pack_dir: Path) -> None:
    edit(pack_dir / "skills/tdd-workflow/SKILL.md", "name: tdd-workflow", "name: other")
    edit(pack_dir / "agents/reviewer.md", "description: Reviews", "summary: Reviews")
    found = errors(pack_dir)
    assert any("SKILL.md:2: error: frontmatter name must be 'tdd-workflow'" in e for e in found), found
    assert any("agents/reviewer.md:1: error: frontmatter needs a description" in e for e in found), found


def test_rego_must_compile(pack_dir: Path) -> None:
    edit(pack_dir / "policies/python_uv/uv.rego", "decisions[decision] if {", "decisions[decision] if {{ (")
    found = errors(pack_dir)
    assert any(e.startswith("policies/python_uv/uv.rego") and "Rego does not compile" in e for e in found), (
        found
    )


def test_rego_package_must_match_the_bundle(pack_dir: Path) -> None:
    edit(pack_dir / "policies/python_uv/uv.rego", "package python_uv", "package other")
    assert any("package must be 'python_uv'" in e for e in errors(pack_dir))


BAD_TEMPLATES: dict[str, tuple[str, str, str]] = {
    "undeclared placeholder": (
        '"https://{{sentry_host}}/mcp"',
        '"https://{{sentry_host}}/{{org}}/mcp"',
        "{{org}} is not declared",
    ),
    "unused placeholder": (
        "credential:",
        "  region:\n    description: Region\ncredential:",
        "'region' is not used",
    ),
    "plain http": ('"https://{{sentry_host}}/mcp"', '"http://{{sentry_host}}/mcp"', "url:"),
    "private host": ('"https://{{sentry_host}}/mcp"', '"https://sentry.internal/mcp"', "not a public host"),
    "credentials in the url": (
        '"https://{{sentry_host}}/mcp"',
        '"https://user:pw@sentry.io/mcp"',
        "no credentials",
    ),
    "name mismatch": ("name: sentry", "name: glitchtip", "must match the file name"),
}


@pytest.mark.parametrize("case", sorted(BAD_TEMPLATES))
def test_mcp_templates(pack_dir: Path, case: str) -> None:
    old, new, message = BAD_TEMPLATES[case]
    path = pack_dir / "mcp/sentry.yaml"
    if case == "unused placeholder":
        edit(path, "credential:", new)
    else:
        edit(path, old, new)
    found = errors(pack_dir)
    assert any(message in e for e in found), found


def test_a_public_host_needs_no_placeholder(pack_dir: Path) -> None:
    path = pack_dir / "mcp/sentry.yaml"
    path.write_text("name: sentry\nurl: https://mcp.sentry.dev/mcp\n")
    assert errors(pack_dir) == []


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("tenant.yaml", "a pack holds no tenant config"),
        ("nodes/team/node.yaml", "a pack holds no tenant config"),
        ("steps.yaml", "a pack holds no tenant config"),
        ("notes.txt", "not part of a pack"),
        ("scripts/run.sh", "not part of a pack"),
        ("standards/nested/deep.md", "standards/ holds <name>.md files only"),
        ("mcp/readme.md", "mcp/ holds <name>.yaml templates only"),
        ("policies/python_uv/data.json", "policies/ holds <bundle>/*.rego files only"),
    ],
)
def test_only_pack_files(pack_dir: Path, path: str, message: str) -> None:
    target = pack_dir / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x: 1\n")
    found = errors(pack_dir)
    assert any(e.startswith(path) and message in e for e in found), found


def test_no_symlinks(pack_dir: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("secret")
    (pack_dir / "standards/link.md").symlink_to(secret)
    assert any("symbolic link" in e for e in errors(pack_dir))


def test_no_tenant_specific_ids(pack_dir: Path) -> None:
    edit(
        pack_dir / "standards/python-style.md",
        "ruff.",
        "ruff. Ask group 3f2b1c4d-1a2b-4c3d-8e9f-001122334455.",
    )
    found = errors(pack_dir)
    assert any(e.startswith("standards/python-style.md:8") and "tenant-specific id" in e for e in found), (
        found
    )


def test_forbidden_terms(pack_dir: Path) -> None:
    edit(pack_dir / "skills/tdd-workflow/checklist.md", "after it", "after it, as at Devleaps")
    found = errors(pack_dir, forbidden=("devleaps",))
    assert any("checklist.md:4" in e and "mentions 'devleaps'" in e for e in found), found
    assert errors(pack_dir) == []  # only when asked
    assert errors(pack_dir, forbidden=("devleap",)) == []  # whole words


def test_size_caps(pack_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pack, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(pack, "MAX_FILES", 5)
    found = errors(pack_dir)
    assert any(e.startswith("pack.yaml") and "larger than" in e for e in found), found
    assert any(e.startswith("(pack)") and "more than 5 files" in e for e in found), found


def test_not_utf8(pack_dir: Path) -> None:
    (pack_dir / "standards/python-style.md").write_bytes(b"\xff\xfe binary")
    assert any("not UTF-8" in e for e in errors(pack_dir))


def test_the_cli_validates_a_pack(capsys: pytest.CaptureFixture[str], pack_dir: Path) -> None:
    assert main(["validate-pack", str(PACK_FIXTURE)]) == 0
    assert "pack python-basics 1.1.0 is valid" in capsys.readouterr().out
    edit(pack_dir / "skills/tdd-workflow/checklist.md", "after it", "after it at Devleaps")
    assert main(["validate-pack", str(pack_dir), "--forbid", "devleaps"]) == 1
    assert "mentions 'devleaps'" in capsys.readouterr().err
