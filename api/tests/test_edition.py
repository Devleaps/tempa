"""Edition, modules and features in discovery and GET /v1/me (TEMPA-320): `community` without any module,
`enterprise` with an enterprise module. `cloud` with the cloud module: its own tests (modules/cloud/tests)."""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tempa_api import main
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import ConfigVersion
from tempa_api.main import create_app
from tempa_api.modules import API_VERSION, Module
from tempa_api.modules.loader import registered
from tests import auth_helpers
from tests.auth_helpers import auth, entra_token
from tests.licence_helpers import throwaway_licence
from tests.sample_module import SAMPLE

OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
EVIDENCE = Module(
    id="evidence",
    version="2.1.0",
    api_version=API_VERSION,
    edition="enterprise",
    features=("evidence_report", "dpia_starter"),
)


def edition(body: dict[str, Any]) -> tuple[Any, Any, Any]:
    return body["edition"], body["modules"], body["features"]


def test_me_reports_the_same(client: TestClient, published: ConfigVersion, settings: Settings) -> None:
    me = client.get("/v1/me", headers=OWNER).json()
    assert edition(me) == edition(client.get("/.well-known/tempa.json").json())


@pytest.fixture
def plain(
    settings: Settings, no_installed_modules: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., FastAPI]]:
    """An app made with the modules a test registers, and none installed; with a licence for the enterprise
    module (TEMPA-323)."""
    licensed = settings.model_copy(update={"licence": throwaway_licence(monkeypatch, "evidence")})
    monkeypatch.setattr(main, "get_settings", lambda: licensed)

    def make(*modules: Module) -> FastAPI:
        with registered(*modules):
            app = create_app()
        app.dependency_overrides[get_settings] = lambda: licensed
        app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
        return app

    yield make


def discovery(app: FastAPI) -> dict[str, object]:
    # Without the lifespan: discovery needs no database.
    body: dict[str, object] = TestClient(app).get("/.well-known/tempa.json").json()
    return body


def test_without_modules_it_is_community(plain: Callable[..., FastAPI]) -> None:
    assert edition(discovery(plain())) == ("community", [], [])


def test_an_enterprise_module_makes_it_enterprise(plain: Callable[..., FastAPI]) -> None:
    body = discovery(plain(EVIDENCE))
    assert edition(body) == (
        "enterprise",
        [{"id": "evidence", "version": "2.1.0", "licence": "active"}],
        ["dpia_starter", "evidence_report"],
    )


def test_without_a_licence_an_enterprise_module_is_left_out(
    plain: Callable[..., FastAPI], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    assert edition(discovery(plain(EVIDENCE))) == ("community", [], [])


def test_an_add_on_changes_no_edition_and_modules_come_in_id_order(plain: Callable[..., FastAPI]) -> None:
    body = discovery(plain(SAMPLE, EVIDENCE))
    assert body["edition"] == "enterprise"
    assert body["modules"] == [
        {"id": "evidence", "version": "2.1.0", "licence": "active"},
        {"id": "sample", "version": "0.1.0", "licence": "active"},
    ]


def test_the_highest_edition_wins(plain: Callable[..., FastAPI]) -> None:
    cloud = Module(id="cloud", version="3.0.0", api_version=API_VERSION, edition="cloud", features=("plans",))
    body = discovery(plain(EVIDENCE, cloud))
    assert body["edition"] == "cloud"
    assert body["features"] == ["dpia_starter", "evidence_report", "plans"]
