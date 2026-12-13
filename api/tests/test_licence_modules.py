"""Enterprise modules and the licence file in a running tempa-api (TEMPA-323, docs/licence.md).

`licensed` is an enterprise module (edition `enterprise`, so it needs a licence under its id) with a read and
a write route and a loop. Its licences are signed with a throwaway key generated here, which the test puts in
the image's key map; the real signing key is never in this repository.
"""

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic_settings import BaseSettings

from tempa_api import licence, main
from tempa_api.auth.deps import PrincipalDep, get_entra_verifier
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import ConfigVersion
from tempa_api.licence import LicencePayload, issue
from tempa_api.licence.runtime import read
from tempa_api.main import create_app
from tempa_api.modules import API_VERSION, MenuItem, Module
from tempa_api.modules.loader import load_modules, registered
from tempa_api.profile.signing import b64url
from tests import auth_helpers
from tests.auth_helpers import auth, entra_token

KEY_ID = "test-not-a-real-key"
OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
LOOP_STARTS: list[str] = []

router = APIRouter(prefix="/v1/licensed", tags=["licensed"])


@router.get("/thing")
def read_thing(principal: PrincipalDep) -> dict[str, Any]:
    return {"read": True}


@router.post("/thing")
def write_thing(principal: PrincipalDep) -> dict[str, Any]:
    return {"written": True}


async def licensed_loop(settings: Settings, module_settings: BaseSettings | None) -> None:
    LOOP_STARTS.append("licensed")
    await asyncio.Event().wait()


LICENSED = Module(
    id="licensed",
    version="1.0.0",
    api_version=API_VERSION,
    routers=(router,),
    loops=(licensed_loop,),
    edition="enterprise",
    features=("licensed",),
    menu=(MenuItem(section="evidence", label="Licensed", href="/licensed", icon="evidence"),),
)
ADD_ON = Module(id="addon", version="1.0.0", api_version=API_VERSION, licence_feature="dashboards")


@pytest.fixture(autouse=True)
def test_key(monkeypatch: pytest.MonkeyPatch) -> Ed25519PrivateKey:
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(licence, "PUBLIC_KEYS", {KEY_ID: b64url(raw)})
    LOOP_STARTS.clear()
    return key


def signed(key: Ed25519PrivateKey, expires_in_days: int, **changes: object) -> str:
    now = datetime.now(UTC)
    fields: dict[str, object] = {
        "licence_id": "lic-test-0001",
        "customer": "Example BV",
        "modules": ("licensed",),
        "developers": 25,
        "not_before": now - timedelta(days=400),
        "expires": now + timedelta(days=expires_in_days),
        "grace_days": 30,
    }
    return issue(key, KEY_ID, LicencePayload.model_validate(fields | changes))


GRANTING = Module(
    id="granting", version="1.0.0", api_version=API_VERSION, edition="cloud", grants_licences=True
)
"""Grants every module that needs a licence, as the cloud module does with its plans (TEMPA-324)."""

Start = Callable[..., TestClient]


@pytest.fixture
def start(
    settings: Settings, db: object, monkeypatch: pytest.MonkeyPatch, no_installed_modules: None
) -> Iterator[Start]:
    """Starts tempa-api with the licensed module and this licence (None: none), and only those modules (with
    `*more` besides): the installed ones, the cloud module among them, would grant it."""
    clients: list[TestClient] = []

    def started(token: str | None, *more: Module) -> TestClient:
        configured = settings.model_copy(update={"licence": token})
        monkeypatch.setattr(main, "get_settings", lambda: configured)
        with registered(LICENSED, *more):
            app = create_app()
        app.dependency_overrides[get_settings] = lambda: configured
        app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
        client = TestClient(app, base_url="https://testserver")
        client.__enter__()
        clients.append(client)
        return client

    yield started
    for client in clients:
        client.__exit__(None, None, None)


def modules_of(client: TestClient) -> dict[str, Any]:
    return {m["id"]: m for m in client.get("/.well-known/tempa.json").json()["modules"]}


def test_without_a_licence_the_module_is_inactive(start: Start, published: ConfigVersion) -> None:
    client = start(None)
    assert client.get("/v1/licensed/thing", headers=OWNER).status_code == 404
    discovery = client.get("/.well-known/tempa.json").json()
    assert "licensed" not in modules_of(client) and "licensed" not in discovery["features"]
    assert discovery["licence"] == {"state": "none", "expires": None, "grace_ends": None}
    assert LOOP_STARTS == []


def test_with_a_valid_licence_the_module_is_active(
    start: Start, test_key: Ed25519PrivateKey, published: ConfigVersion
) -> None:
    client = start(signed(test_key, 100))
    assert client.get("/v1/licensed/thing", headers=OWNER).json() == {"read": True}
    assert client.post("/v1/licensed/thing", headers=OWNER).json() == {"written": True}
    discovery = client.get("/.well-known/tempa.json").json()
    assert discovery["edition"] == "enterprise" and "licensed" in discovery["features"]
    assert modules_of(client)["licensed"]["licence"] == "active"
    assert discovery["licence"]["state"] == "valid"
    assert "Example BV" not in str(discovery) and "lic-test-0001" not in str(discovery)
    assert LOOP_STARTS == ["licensed"]


def test_a_tampered_licence_keeps_the_module_inactive_and_the_core_running(
    start: Start, test_key: Ed25519PrivateKey, published: ConfigVersion
) -> None:
    header, body, signature = signed(test_key, 100).split(".")
    client = start(f"{header}.{body}x.{signature}")
    assert client.get("/v1/licensed/thing", headers=OWNER).status_code == 404
    assert client.get("/.well-known/tempa.json").json()["licence"]["state"] == "invalid"
    # The core never depends on the licence: the overview and the console identity work.
    assert client.get("/v1/me", headers=OWNER).status_code == 200
    assert client.get("/v1/overview", headers=OWNER).status_code == 200
    assert modules_of(client) == {}


def test_a_module_that_grants_licences_runs_the_module_without_one(
    start: Start, published: ConfigVersion
) -> None:
    """Tempa Cloud grants the enterprise modules through its plans (TEMPA-324): no licence file needed."""
    client = start(None, GRANTING)
    assert client.post("/v1/licensed/thing", headers=OWNER).json() == {"written": True}
    discovery = client.get("/.well-known/tempa.json").json()
    assert discovery["edition"] == "cloud" and "licensed" in discovery["features"]
    assert modules_of(client)["licensed"]["licence"] == "active"
    assert discovery["licence"] == {"state": "none", "expires": None, "grace_ends": None}
    # Nothing on the installation asks a licence: no notice for the platform owners.
    assert client.get("/v1/overview", headers=OWNER).json()["licence"] is None
    assert LOOP_STARTS == ["licensed"]


def test_in_the_grace_the_module_still_works(
    start: Start, test_key: Ed25519PrivateKey, published: ConfigVersion
) -> None:
    client = start(signed(test_key, -5))
    assert client.post("/v1/licensed/thing", headers=OWNER).status_code == 200
    assert modules_of(client)["licensed"]["licence"] == "grace"
    notice = client.get("/v1/overview", headers=OWNER).json()["licence"]
    assert notice["state"] == "grace" and "turn read-only on" in notice["notice"]
    assert notice["customer"] == "Example BV" and notice["modules"] == {"licensed": "grace"}


def test_after_the_grace_the_module_is_read_only(
    start: Start, test_key: Ed25519PrivateKey, published: ConfigVersion
) -> None:
    client = start(signed(test_key, -31))
    assert client.get("/v1/licensed/thing", headers=OWNER).json() == {"read": True}
    refused = client.post("/v1/licensed/thing", headers=OWNER)
    assert refused.status_code == 403
    assert "read-only" in refused.json()["detail"] and "grace period ended" in refused.json()["detail"]
    assert modules_of(client)["licensed"]["licence"] == "read_only"
    assert LOOP_STARTS == []  # a read-only module's loops do not start
    # The core never asks the licence: the overview is served as before.
    assert client.get("/v1/overview", headers=OWNER).status_code == 200


def test_platform_owners_see_a_notice_30_days_before_expiry(
    start: Start, test_key: Ed25519PrivateKey, published: ConfigVersion
) -> None:
    client = start(signed(test_key, 20))
    section = client.get("/v1/overview", headers=OWNER).json()["licence"]
    assert section["state"] == "valid" and "expires on" in section["notice"]


def test_no_notice_on_an_installation_without_licensed_modules(
    settings: Settings, published: ConfigVersion, client: TestClient
) -> None:
    assert client.get("/v1/overview", headers=OWNER).json()["licence"] is None


def test_the_daily_read_applies_a_replaced_licence(
    start: Start, test_key: Ed25519PrivateKey, published: ConfigVersion, settings: Settings
) -> None:
    client = start(signed(test_key, 100))
    app: FastAPI = client.app  # type: ignore[assignment]
    assert client.post("/v1/licensed/thing", headers=OWNER).status_code == 200
    expired = settings.model_copy(update={"licence": signed(test_key, -40)})
    app.state.modules.licensing.refresh(read(expired))
    assert client.post("/v1/licensed/thing", headers=OWNER).status_code == 403
    assert client.get("/v1/licensed/thing", headers=OWNER).status_code == 200
    garbage = settings.model_copy(update={"licence": "not.a.licence"})
    app.state.modules.licensing.refresh(read(garbage))
    assert client.get("/v1/licensed/thing", headers=OWNER).status_code == 403


def test_a_licence_for_other_modules_leaves_this_one_out(
    test_key: Ed25519PrivateKey, no_installed_modules: None
) -> None:
    token = signed(test_key, 100, modules=("dashboards",))
    check = licence.check(token, licence.PUBLIC_KEYS, datetime.now(UTC))
    with registered(LICENSED, ADD_ON):
        active = load_modules(check)
    assert [m.id for m in active.modules] == ["addon"]


def test_a_licence_feature_names_what_the_licence_must_list() -> None:
    assert LICENSED.licence_name == "licensed"
    assert ADD_ON.licence_name == "dashboards"
    assert Module(id="plain", version="1", api_version=API_VERSION).licence_name is None
    assert Module(id="c", version="1", api_version=API_VERSION, edition="cloud").licence_name is None


def test_licence_and_licence_file_together_refuse_to_start(tmp_path: Any) -> None:
    with pytest.raises(ValueError, match="not both"):
        Settings(licence="x", licence_file=tmp_path / "licence")


def test_an_unreadable_licence_file_is_an_invalid_licence(tmp_path: Any) -> None:
    found = read(Settings(licence_file=tmp_path / "missing.licence"))
    assert found.licence is None and found.problem is not None and "TEMPA_LICENCE_FILE" in found.problem


def test_the_licence_file_is_read(tmp_path: Any, test_key: Ed25519PrivateKey) -> None:
    path = tmp_path / "example.licence"
    path.write_text(signed(test_key, 100) + "\n")
    found = read(Settings(licence_file=path))
    assert found.licence is not None and found.licence.payload.licence_id == "lic-test-0001"
