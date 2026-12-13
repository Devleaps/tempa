"""The core never imports a module (TEMPA-324, docs/modules.md): tempa-api builds, starts and passes its tests
without modules/ (the public core is published without it), and a module plugs in only through its entry
point. A module may import the core; the core's code and tests import only `tempa_api`, `tempa_config` and
their own helpers."""

import ast
from pathlib import Path

API_DIR = Path(__file__).parents[1]
CORE = ("tempa_api", "tempa_config", "tests", "migrations", "policy")


def imported(path: Path) -> set[str]:
    """The top-level packages a Python file imports."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_the_core_imports_no_module() -> None:
    offending = {}
    for folder in CORE:
        for path in sorted((API_DIR / folder).rglob("*.py")):
            modules = {name for name in imported(path) if name.startswith("tempa_") and name not in CORE}
            if modules:
                offending[str(path.relative_to(API_DIR))] = sorted(modules)
    assert not offending, f"the core imports modules: {offending}"


def test_the_check_sees_an_import_of_a_module(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text("import tempa_api\nfrom tempa_evidence.routes import router\nfrom . import x\n")
    assert imported(sample) == {"tempa_api", "tempa_evidence"}
