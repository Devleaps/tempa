"""TEMPA_TELEMETRY_STORE=none (TEMPA-330): telemetry is accepted and forwarded, not kept, and the screens that
read it say where it went instead of failing."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from tempa_api import kpis
from tempa_api.config import Settings
from tempa_api.telemetry.forwarder import get_forwarder
from tempa_api.telemetry_store import stores
from tests import telemetry_samples as s
from tests.auth_helpers import auth
from tests.test_kpis import OWNER, kpi
from tests.test_kpis import fleet as fleet  # noqa: F401 (the fleet fixture)
from tests.test_telemetry_store_postgres import Collector, post


@pytest.fixture
def none(settings: Settings) -> Settings:
    settings.telemetry_store = "none"
    settings.clickhouse_url = None
    return settings


@pytest.mark.usefixtures("fleet")
def test_the_telemetry_kpis_say_where_telemetry_goes(client: TestClient, none: Settings) -> None:
    for name in ("active_use", "policy_decisions", "harness_use"):
        response = kpi(client, OWNER, name)
        assert response.status_code == 409, name
        assert response.json() == {"detail": kpis.TELEMETRY_ELSEWHERE}
    assert kpi(client, OWNER, "enrolment").status_code == 200  # Postgres: unaffected


@pytest.mark.usefixtures("fleet")
def test_the_work_board_guardrails_and_my_decisions_say_it_too(
    client: TestClient,
    none: Settings,
) -> None:
    for path in (
        "/v1/work/now",
        "/v1/work/items",
        "/v1/work/delivered",
        "/v1/guardrails/asks",
        "/v1/me/decisions",
    ):
        response = client.get(path, headers=auth(OWNER))
        assert response.status_code == 409, path
        assert response.json()["detail"].startswith("telemetry is sent to your own OTEL product")


@pytest.mark.usefixtures("fleet")
def test_without_a_store_configured_it_stays_a_503(client: TestClient, settings: Settings) -> None:
    settings.clickhouse_url = None
    assert kpi(client, OWNER, "active_use").status_code == 503


def test_none_is_no_store_and_cannot_delete(none: Settings) -> None:
    assert stores.from_settings(none) is None and stores.deleter(none) is None
    assert stores.probe(none)["configured"] is False


def test_ingest_forwards_and_keeps_nothing(client: TestClient, app: FastAPI, none: Settings) -> None:
    none.telemetry_token_secret = SecretStr(s.TOKEN_SECRET)
    none.telemetry_pseudonym_secret = SecretStr(s.PSEUDONYM_SECRET)
    none.public_url = s.ISSUER
    collector = Collector()
    app.dependency_overrides[get_forwarder] = lambda: collector
    assert post(client, s.tempa_logs("none-session")).status_code == 200
    assert collector.paths == ["/v1/logs"]
    collector.fail = True
    assert (
        post(client, s.tempa_logs("none-session")).status_code == 503
    )  # nothing kept: the client sends again


def test_none_needs_a_collector_to_forward_to() -> None:
    with pytest.raises(ValidationError, match="TEMPA_OTEL_COLLECTOR_URL"):
        Settings(telemetry_store="none", otel_collector_url="")
    assert Settings(telemetry_store="none").telemetry_store_kind == "none"
