"""The modules' console menu (TEMPA-319): an item shows only when its module runs, the licence turns its
feature on and the person holds one of its roles. `GET /v1/me` hands tempa-web the items for the caller."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from tempa_api import licence, main
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import ConfigVersion
from tempa_api.licence import Check, LicencePayload, issue
from tempa_api.licence.runtime import Licensing
from tempa_api.main import create_app
from tempa_api.modules import API_VERSION, MenuItem, Module
from tempa_api.modules.loader import ActiveModules, registered
from tempa_api.profile.signing import b64url
from tests import auth_helpers
from tests.auth_helpers import auth, entra_token
from tests.licence_helpers import throwaway_licence

NOW = datetime.now(UTC)
REPORTS = MenuItem(
    section="evidence",
    label="Reports",
    href="/reports",
    icon="evidence",
    roles=("platform_owner", "auditor"),
    feature="reports",
)
OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
EVERYONE = MenuItem(section="me", label="My reports", href="/reports/mine", icon="profile")
NEEDS_OTHER = MenuItem(
    section="insights", label="Dashboards", href="/dashboards", icon="dashboard", feature="dash"
)
ENTERPRISE = Module(
    id="reports",
    version="1.0.0",
    api_version=API_VERSION,
    edition="enterprise",
    features=("reports",),
    menu=(REPORTS, EVERYONE, NEEDS_OTHER),
)
ADD_ON = Module(
    id="addon",
    version="1.0.0",
    api_version=API_VERSION,
    menu=(MenuItem(section="admin", label="Add-on", href="/addon", icon="settings"),),
)


def check_for(*modules: str, expires_in_days: int = 100) -> Check:
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    payload = LicencePayload(
        licence_id="lic-test",
        customer="Example BV",
        modules=modules,
        not_before=NOW - timedelta(days=400),
        expires=NOW + timedelta(days=expires_in_days),
        grace_days=30,
    )
    return licence.check(issue(key, "test-key", payload), {"test-key": b64url(raw)}, NOW)


def active(check: Check, *modules: Module) -> ActiveModules:
    """The modules as `load_modules` would have loaded them, with this licence."""
    names = {m.id: m.licence_name for m in modules}
    return ActiveModules(modules=modules, licensing=Licensing(check, names))


def hrefs(items: list[dict[str, object]]) -> list[object]:
    return [item["href"] for item in items]


def test_an_item_shows_when_the_module_runs_the_feature_is_on_and_the_role_allows() -> None:
    shown = active(check_for("reports"), ENTERPRISE).menu_json({"platform_owner"}, NOW)
    assert hrefs(shown) == ["/reports", "/reports/mine"]
    assert shown[0] == {
        "module": "reports",
        "section": "evidence",
        "label": "Reports",
        "href": "/reports",
        "icon": "evidence",
        "read_only": False,
    }


def test_a_role_the_item_does_not_name_hides_it() -> None:
    shown = active(check_for("reports"), ENTERPRISE).menu_json({"developer", "team_lead"}, NOW)
    assert hrefs(shown) == ["/reports/mine"]  # the item without roles is anyone's


def test_without_a_licence_the_module_shows_nothing() -> None:
    assert active(Check(), ENTERPRISE).menu_json({"platform_owner"}, NOW) == []


def test_a_licence_that_turned_invalid_hides_the_items() -> None:
    modules = active(check_for("reports"), ENTERPRISE)
    modules.licensing.refresh(Check(problem="the licence's signature does not verify"))
    assert modules.menu_json({"platform_owner"}, NOW) == []
    assert modules.features(NOW) == set()


def test_a_feature_the_licence_does_not_turn_on_hides_the_item() -> None:
    shown = active(check_for("reports"), ENTERPRISE).menu_json({"platform_owner"}, NOW)
    assert "/dashboards" not in hrefs(shown)  # no running module adds `dash`
    with_dash = Module(id="dash", version="1", api_version=API_VERSION, features=("dash",))
    shown = active(check_for("reports"), ENTERPRISE, with_dash).menu_json({"platform_owner"}, NOW)
    assert "/dashboards" in hrefs(shown)


def test_a_read_only_module_keeps_its_items_marked_read_only() -> None:
    shown = active(check_for("reports", expires_in_days=-40), ENTERPRISE).menu_json({"auditor"}, NOW)
    assert hrefs(shown) == ["/reports", "/reports/mine"]
    assert all(item["read_only"] for item in shown)


def test_a_module_without_a_licence_need_shows_its_items() -> None:
    assert hrefs(active(Check(), ADD_ON).menu_json(set(), NOW)) == ["/addon"]


# --- GET /v1/me ---------------------------------------------------------------------------------------------


@pytest.fixture
def licensed_client(
    settings: Settings, db: object, monkeypatch: pytest.MonkeyPatch, no_installed_modules: None
) -> Iterator[TestClient]:
    configured = settings.model_copy(update={"licence": throwaway_licence(monkeypatch, "reports")})
    monkeypatch.setattr(main, "get_settings", lambda: configured)
    with registered(ENTERPRISE):
        app = create_app()
    app.dependency_overrides[get_settings] = lambda: configured
    app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def test_me_hands_the_console_the_callers_items(
    licensed_client: TestClient, published: ConfigVersion
) -> None:
    owner = licensed_client.get("/v1/me", headers=OWNER)
    assert owner.status_code == 200, owner.text
    assert hrefs(owner.json()["menu"]) == ["/reports", "/reports/mine"]
    developer = licensed_client.get("/v1/me", headers=auth(entra_token("dev@example.com", ["grp-platform"])))
    assert hrefs(developer.json()["menu"]) == ["/reports/mine"]


def test_the_cloud_module_adds_no_menu_items(client: TestClient, published: ConfigVersion) -> None:
    me = client.get("/v1/me", headers=auth(entra_token("owner@example.com", ["grp-platform-owners"])))
    assert [item for item in me.json()["menu"] if item["module"] == "cloud"] == []
