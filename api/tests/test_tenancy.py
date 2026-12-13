"""Which tenant a request works in (TEMPA-050): the pure mapping, and a guard on the installation tenant."""

import ast
from pathlib import Path

import pytest

from tempa_api import tenancy
from tempa_api.config import Settings

HOME_DIR = "11111111-2222-3333-4444-555555555555"
ACME_DIR = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
PACKAGE = Path(tenancy.__file__).parent


def resolve(directory: str, claimed_by: list[str], home_directory: str | None = HOME_DIR) -> str | None:
    return tenancy.tenant_for_directory(
        directory, claimed_by=claimed_by, home_tenant="devleaps", home_directory=home_directory
    )


def test_the_installations_own_directory_is_the_home_tenant() -> None:
    assert resolve(HOME_DIR, []) == "devleaps"


def test_a_directory_belongs_to_the_tenant_that_lists_it() -> None:
    assert resolve(ACME_DIR, ["acme"]) == "acme"


def test_an_unknown_directory_has_no_tenant() -> None:
    assert resolve(ACME_DIR, []) is None
    assert resolve(ACME_DIR, [], home_directory=None) is None


def test_a_directory_claimed_twice_has_no_tenant() -> None:
    """Two tenants listing the same directory is a misconfiguration; never guess between them."""
    assert resolve(ACME_DIR, ["acme", "globex"]) is None
    assert resolve(HOME_DIR, ["acme"]) is None


def test_the_home_tenant_listing_its_own_directory_is_no_conflict() -> None:
    assert resolve(HOME_DIR, ["devleaps"]) == "devleaps"


def test_directory_ids_compare_case_insensitively() -> None:
    assert resolve(HOME_DIR.upper(), []) == "devleaps"
    assert tenancy.directories_of({"entra_tenant_ids": [ACME_DIR.upper(), " ", 3]}) == frozenset({ACME_DIR})


@pytest.mark.parametrize("settings", [{}, {"entra_tenant_ids": "not-a-list"}, {"entra_tenant_ids": None}])
def test_tenant_settings_without_a_directory_list_claim_nothing(settings: dict[str, object]) -> None:
    assert tenancy.directories_of(settings) == frozenset()


def test_home_tenant_is_the_configured_tenant() -> None:
    assert tenancy.home_tenant(Settings(tenant_id="devleaps")) == "devleaps"


def _reads_installation_tenant(tree: ast.AST) -> list[int]:
    """Lines that read `<something settings>.tenant_id` or `get_settings().tenant_id`."""
    lines = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and node.attr == "tenant_id"):
            continue
        target = node.value
        name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", "")
        called = isinstance(target, ast.Call) and getattr(target.func, "id", "") == "get_settings"
        if "settings" in name.lower() or called:
            lines.append(node.lineno)
    return lines


def test_only_the_tenancy_module_reads_the_installation_tenant() -> None:
    """Handlers and services get the tenant from the caller; `settings.tenant_id` is only the home tenant
    and is read in one place (`tenancy.home_tenant`), so it cannot creep back into a request path."""
    allowed = {PACKAGE / "tenancy.py", PACKAGE / "config.py"}
    offenders = {
        str(path.relative_to(PACKAGE.parent)): lines
        for path in sorted(PACKAGE.rglob("*.py"))
        if path not in allowed and (lines := _reads_installation_tenant(ast.parse(path.read_text())))
    }
    assert offenders == {}


def test_the_guard_catches_a_read() -> None:
    assert _reads_installation_tenant(ast.parse("x = settings.tenant_id")) == [1]
    assert _reads_installation_tenant(ast.parse("x = self.settings.tenant_id")) == [1]
    assert _reads_installation_tenant(ast.parse("x = get_settings().tenant_id")) == [1]
    assert _reads_installation_tenant(ast.parse("x = principal.tenant_id")) == []
