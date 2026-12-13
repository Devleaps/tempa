"""Telemetry token endpoint (TEMPA-031)."""

import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, Tenant, User
from tempa_api.telemetry.issue import ingest_per_minute_of
from tempa_api.telemetry.retention import effective_retention
from tempa_api.telemetry.token import Retention, TelemetryClaims, verify
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_repo_node_scope import NL_ADMIN
from tests.test_repo_node_scope import device_token as entra_device_token

SECRET = "telemetry-secret-0123456789abcdef-0123456789"


@pytest.fixture
def telemetry(settings: Settings) -> Settings:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    settings.telemetry_token_secret = SecretStr(SECRET)
    settings.otel_endpoint = "https://tempa.test/v1/otlp"
    return settings


def device_token(client: TestClient, db: Session, settings: Settings, groups: list[str]) -> tuple[str, str]:
    me = client.get("/v1/me", headers=auth(entra_token("dev@example.com", groups))).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    device = Device(user_id=user.id)
    db.add(device)
    db.commit()
    return str(device.id), issue_access_token(
        settings, user_id=user.id, device_id=device.id, tenant_id="devleaps"
    )


def test_token_carries_the_profile(
    client: TestClient, telemetry: Settings, published: ConfigVersion, db: Session
) -> None:
    device_id, token = device_token(client, db, telemetry, ["grp-platform"])
    response = client.post(
        "/v1/telemetry/token", json={"repo": "git@github.com:Devleaps/shop.git"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["otel_endpoint"] == "https://tempa.test/v1/otlp"
    assert body["headers"] == {"Authorization": f"Bearer {body['token']}"}
    claims = verify(body["token"], secret=SECRET, issuer="https://tempa.test")
    assert claims.sub == device_id
    assert (claims.tenant, claims.node, claims.team) == ("devleaps", "team-platform", "team-platform")
    assert claims.node_path == "devleaps.opco-nl.dept-delivery.team-platform"
    assert claims.profile_version == "fixture1"
    assert claims.content is False
    assert (claims.prompts, claims.tool_details) == (False, False)
    # devleaps is the home tenant: no plan caps its retention (TEMPA-285), the installation's defaults apply.
    assert (claims.retention.events_days, claims.retention.aggregates_days) == (90, 396)


def test_content_opt_in_and_retention_from_the_tenant(
    client: TestClient, telemetry: Settings, db: Session, tmp_path: Path
) -> None:
    repo = tmp_path / "config"
    shutil.copytree(CONFIG_FIXTURE, repo)
    tenant_yaml = repo / "tenant.yaml"
    tenant_yaml.write_text(
        tenant_yaml.read_text().replace(
            "profile_ttl: 7d\n", "profile_ttl: 7d\nretention_days: { events: 30, aggregates: 200 }\n"
        )
    )
    node = repo / "nodes/opco-nl/team-data/node.yaml"
    node.write_text(node.read_text() + "settings:\n  log_prompts: { mode: open, value: true }\n")
    publish_config(db, repo)
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None
    tenant.plan = "enterprise"  # a custom retention: no plan cap (TEMPA-285)
    db.commit()
    _, token = device_token(client, db, telemetry, ["grp-data"])
    body = client.post("/v1/telemetry/token", json={}, headers=auth(token)).json()
    claims = verify(body["token"], secret=SECRET, issuer="https://tempa.test")
    assert (claims.node, claims.content) == ("team-data", True)
    # Prompts only: the repo's profile did not turn on tool details (#590).
    assert (claims.prompts, claims.tool_details) == (True, False)
    assert (claims.retention.events_days, claims.retention.aggregates_days) == (30, 200)
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None and tenant.settings["retention_days"] == {"events": 30, "aggregates": 200}


def test_content_capture_follows_the_repo_not_the_device(
    client: TestClient, telemetry: Settings, db: Session, tmp_path: Path
) -> None:
    """#590: one device, two repos. Only the repo whose profile opts in gets a token that keeps prompts."""
    repo = tmp_path / "config"
    shutil.copytree(CONFIG_FIXTURE, repo)
    node = repo / "nodes/opco-nl/team-data/node.yaml"
    node.write_text(node.read_text() + "settings:\n  log_prompts: { mode: open, value: true }\n")
    publish_config(db, repo)
    # The opco admin role covers both teams, so each repo picks its own node (TEMPA-215).
    token, _ = entra_device_token(client, db, telemetry, NL_ADMIN)

    def claims_for(remote: str) -> TelemetryClaims:
        body = client.post("/v1/telemetry/token", json={"repo": remote}, headers=auth(token)).json()
        return verify(body["token"], secret=SECRET, issuer="https://tempa.test")

    opted_in = claims_for("git@github.com:Devleaps/analytics.git")
    other = claims_for("git@github.com:Devleaps/shop.git")
    assert (opted_in.node, opted_in.prompts, opted_in.tool_details) == ("team-data", True, False)
    assert (other.node, other.prompts, other.tool_details, other.content) == (
        "team-platform",
        False,
        False,
        False,
    )


def test_revoked_device_gets_no_token(
    client: TestClient, telemetry: Settings, published: ConfigVersion, db: Session
) -> None:
    device_id, token = device_token(client, db, telemetry, ["grp-platform"])
    admin = entra_token("owner@example.com", ["grp-platform-owners"])
    assert client.post(f"/v1/devices/{device_id}/revoke", headers=auth(admin)).status_code == 200
    response = client.post("/v1/telemetry/token", json={}, headers=auth(token))
    assert response.status_code == 401
    assert "revoked" in response.json()["detail"]


def test_needs_a_device_and_the_secret(
    client: TestClient, settings: Settings, published: ConfigVersion, db: Session
) -> None:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    _, token = device_token(client, db, settings, ["grp-platform"])
    assert client.post("/v1/telemetry/token", json={}, headers=auth(token)).status_code == 503
    settings.telemetry_token_secret = SecretStr(SECRET)
    entra = entra_token("dev@example.com", ["grp-platform"])
    assert client.post("/v1/telemetry/token", json={}, headers=auth(entra)).status_code == 400


# --- retention and ingest quota per tenant (TEMPA-054) -----------------------------------------------------


def test_retention_default_applies_when_the_tenant_sets_none() -> None:
    default = Retention(events_days=45, aggregates_days=400)
    assert effective_retention(default) == default
    assert effective_retention(default, {}) == default
    assert effective_retention(default, {"events": 30}) == Retention(events_days=30, aggregates_days=400)
    assert effective_retention(default, {"events": 30, "aggregates": 200}) == Retention(
        events_days=30, aggregates_days=200
    )


@pytest.mark.parametrize(
    ("tenant_settings", "expected"),
    [
        ({}, None),
        ({"telemetry": {"ingest_per_minute": 500}}, 500),
        ({"telemetry": {"ingest_per_minute": 0}}, 0),  # no limit
        # Malformed: the installation default.
        ({"telemetry": {"ingest_per_minute": -1}}, None),
        ({"telemetry": {"ingest_per_minute": "500"}}, None),
        ({"telemetry": {"ingest_per_minute": True}}, None),
        ({"telemetry": "500"}, None),
    ],
)
def test_ingest_quota_override_from_the_tenant_settings(
    tenant_settings: dict[str, Any], expected: int | None
) -> None:
    assert ingest_per_minute_of(tenant_settings) == expected


def test_token_carries_the_installation_retention_default_and_the_tenant_quota(
    client: TestClient, telemetry: Settings, published: ConfigVersion, db: Session
) -> None:
    telemetry.telemetry_retention_events_days = 45
    telemetry.telemetry_retention_aggregates_days = 400
    business = db.get(Tenant, "devleaps")
    assert business is not None
    business.plan = "business"  # 396 days, but the home tenant is not capped by its plan (TEMPA-285)
    db.commit()
    _, token = device_token(client, db, telemetry, ["grp-platform"])

    def claims() -> TelemetryClaims:
        body = client.post("/v1/telemetry/token", json={}, headers=auth(token)).json()
        return verify(body["token"], secret=SECRET, issuer="https://tempa.test")

    # The fixture's tenant.yaml sets no retention_days: the installation default applies.
    assert (claims().retention.events_days, claims().retention.aggregates_days) == (45, 400)
    assert claims().ingest_per_minute is None

    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None
    tenant.settings = {**tenant.settings, "telemetry": {"ingest_per_minute": 500}}
    db.commit()
    assert claims().ingest_per_minute == 500
