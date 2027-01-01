"""Tenant lifecycle (TEMPA-055): the operator gate, create, suspend and reactivate, export, delete.

`devleaps` is the home tenant, `acme` a second tenant with its own Entra directory, both with a live config, a
signed-in owner and developer, a device and audit entries (like tests/test_tenant_isolation.py).
`ops@example.com` is the installation's operator.
"""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.entra import EntraClaims
from tempa_api.auth.tokens import hash_secret, issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import (
    Account,
    Asset,
    Assignment,
    AuditForwarding,
    AuditLog,
    Base,
    BillingAccount,
    BillingInvoice,
    BillingNotice,
    BillingSeatReport,
    ConfigBlob,
    ConfigBundle,
    ConfigDraft,
    ConfigDraftApproval,
    ConfigKillSwitch,
    ConfigRollout,
    ConfigSyncRun,
    ConfigToken,
    ConfigVersion,
    DecideTally,
    DecisionTrail,
    DecisionTrailCommit,
    DecisionTrailPullCommits,
    DecisionTrailSegment,
    DecisionTrailSession,
    DecisionTrailSessionPart,
    Device,
    DeviceAuthorization,
    DirectoryRequest,
    ExceptionRequest,
    GitConnection,
    Identity,
    Invitation,
    JoinRequest,
    KillListEntry,
    LibrarySubscription,
    McpClient,
    McpConnectState,
    McpGrant,
    McpOAuthClient,
    McpRefreshToken,
    McpUserConnection,
    Member,
    Node,
    NotificationDelivery,
    NotificationEvent,
    NotificationSetting,
    PolicyModule,
    Profile,
    RefreshToken,
    Repo,
    TelemetryDeletion,
    Tenant,
    TenantBranding,
    TenantDomain,
    TenantSecret,
    TrailCheckPull,
    TrailCheckRepo,
    TrailCheckResult,
    TrailDeclaration,
    UsageDaily,
    User,
)
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.device import DEVICE_GRANT, get_code_exchanger
from tempa_api.routes.operator import get_telemetry_writer
from tempa_api.services import lifecycle, tenant_settings
from tempa_api.services.lifecycle import GLOBAL_TABLES, TENANT_TABLES
from tempa_api.services.tenant_status import StatusCache
from tempa_api.telemetry.forwarder import get_forwarder
from tempa_api.telemetry_store import StoreUnavailable
from tempa_api.telemetry_store.clickhouse.client import ClickHouseWriter
from tempa_api.tenancy import is_operator
from tests import telemetry_samples as s
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, DirectoriesVerifier, auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_decision_trail import seed_trail
from tests.test_mcp_server import HEADERS as MCP_HEADERS
from tests.test_mcp_user_sign_in import seed_sign_in
from tests.test_policy_engine import event
from tests.test_session_trail import seed_session_trail
from tests.test_tenant_isolation import acme_config
from tests.test_trail_check import seed_trail_check

SECRET = "test-token-secret-0123456789abcdef-xyz"
OPERATOR_EMAIL = "ops@example.com"
OPERATOR = auth(entra_token(OPERATOR_EMAIL, []))
HOME_OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
ACME_OWNER = auth(entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT))
ACME_DEV = auth(entra_token("dev@acme.example", ["grp-platform"], tenant=ACME_ENTRA_TENANT))
GLOBEX_DIRECTORY = "99999999-8888-7777-6666-555555555555"
HOME_SECOND_DIRECTORY = "12345678-1234-1234-1234-123456789abc"
"""A second directory the home tenant claims: its sign-ins land in the home tenant but are no operators."""


class FakeForwarder:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def forward(self, path: str, payload: bytes) -> int:
        self.calls.append(path)
        return 200


class FakeWriter:
    def __init__(self, fail: bool = False) -> None:
        self.deleted: list[str] = []
        self.fail = fail

    def delete_tenant(self, tenant_id: str) -> None:
        if self.fail:
            raise StoreUnavailable("ConnectError: clickhouse is down")
        self.deleted.append(tenant_id)


class Exchanger:
    """Entra's sign-in for the device page, from acme's directory."""

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        return f"https://login.example/authorize?state={state}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> EntraClaims:
        return EntraClaims(
            subject="oid-acme-dev",
            tenant_id=ACME_ENTRA_TENANT,
            email="dev@acme.example",
            name="Dev",
            groups=frozenset({"grp-platform"}),
        )


@pytest.fixture
def world(
    app: FastAPI, client: TestClient, settings: Settings, db: Session, tmp_path: Path
) -> dict[str, Any]:
    """Both tenants with a live config, owners, developers, a device each (with a refresh token), a kill list
    entry and audit entries; the operator configured."""
    settings.token_secret = SECRET
    settings.operators = ["OPS@example.com"]  # compared case-insensitively
    settings.telemetry_token_secret = SecretStr(s.TOKEN_SECRET)
    settings.telemetry_pseudonym_secret = SecretStr(s.PSEUDONYM_SECRET)
    settings.public_url = s.ISSUER
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT, HOME_SECOND_DIRECTORY, GLOBEX_DIRECTORY
    )
    app.dependency_overrides[get_code_exchanger] = Exchanger
    app.dependency_overrides[get_forwarder] = FakeForwarder
    app.dependency_overrides[get_telemetry_writer] = lambda: None
    db.add(Tenant(id="acme", name="acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.add(
        Tenant(
            id="devleaps", name="devleaps", platform_settings={"entra_tenant_ids": [HOME_SECOND_DIRECTORY]}
        )
    )
    db.commit()
    publish_config(db, CONFIG_FIXTURE, sha="devleaps-1")
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    devices: dict[str, str] = {}
    refresh: dict[str, str] = {}
    for tenant, owner, dev in (
        ("devleaps", HOME_OWNER, auth(entra_token("dev@example.com", ["grp-platform"]))),
        ("acme", ACME_OWNER, ACME_DEV),
    ):
        assert client.get("/v1/me", headers=owner).json()["tenant"] == tenant
        me = client.get("/v1/me", headers=dev).json()
        user_id = uuid.UUID(me["user_id"])
        device = Device(user_id=user_id, name=f"{tenant}-laptop")
        db.add(device)
        db.flush()
        raw = f"trt_{tenant}-refresh-secret"

        db.add(
            RefreshToken(
                device_id=device.id,
                token_hash=hash_secret(raw),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.commit()
        devices[tenant] = issue_access_token(settings, user_id=user_id, device_id=device.id, tenant_id=tenant)
        refresh[tenant] = raw
        killed = client.post(
            "/v1/kill-list", json={"kind": "skill", "name": f"{tenant}-skill", "reason": "r"}, headers=owner
        )
        assert killed.status_code == 201, killed.text
    return {"devices": devices, "refresh": refresh}


def audit_rows(db: Session, tenant: str, action: str) -> list[AuditLog]:
    db.expire_all()
    return list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.tenant_id == tenant, AuditLog.action == action)
            .order_by(AuditLog.id)
        )
    )


# --- the operator ------------------------------------------------------------------------------------------


def test_is_operator_only_for_the_home_directory(settings: Settings) -> None:
    settings.operators = [" Ops@Example.com "]
    home = {"tenant_id": "devleaps", "directory": ENTRA_TENANT.upper()}
    assert is_operator(settings, **home, email="ops@example.com")
    assert not is_operator(settings, **home, email="owner@example.com")
    assert not is_operator(settings, tenant_id="acme", directory=ENTRA_TENANT, email="ops@example.com")
    assert not is_operator(
        settings, tenant_id="devleaps", directory=HOME_SECOND_DIRECTORY, email="ops@example.com"
    )
    settings.entra_tenant_id = None
    assert not is_operator(settings, **home, email="ops@example.com")


def test_operators_reach_the_operator_api(client: TestClient, world: dict[str, Any]) -> None:
    response = client.get("/v1/operator/tenants", headers=OPERATOR)
    assert response.status_code == 200, response.text
    tenants = {t["id"]: t for t in response.json()["tenants"]}
    assert set(tenants) == {"devleaps", "acme"}
    assert tenants["devleaps"]["home"] and not tenants["acme"]["home"]
    assert tenants["acme"]["status"] == "active"
    assert tenants["acme"]["entra_tenant_ids"] == [ACME_ENTRA_TENANT]


@pytest.mark.parametrize(
    "who",
    [
        "home platform owner",
        "operator e-mail from another tenant's directory",
        "operator e-mail from another directory of the home tenant",
        "operator e-mail with a device token",
        "nobody",
    ],
)
def test_everyone_else_is_refused(
    client: TestClient, world: dict[str, Any], db: Session, settings: Settings, who: str
) -> None:
    db.add(Tenant(id="globex", name="Globex", platform_settings={"entra_tenant_ids": [GLOBEX_DIRECTORY]}))
    db.commit()
    headers: dict[str, str] = {}
    if who == "home platform owner":
        headers = HOME_OWNER
    elif who == "operator e-mail from another tenant's directory":
        headers = auth(entra_token(OPERATOR_EMAIL, [], tenant=GLOBEX_DIRECTORY))
        assert client.get("/v1/me", headers=headers).json()["tenant"] == "globex"
    elif who == "operator e-mail from another directory of the home tenant":
        # Lands in the home tenant, but that directory could hand out any address: not the operator.
        headers = auth(entra_token(OPERATOR_EMAIL, [], tenant=HOME_SECOND_DIRECTORY))
        assert client.get("/v1/me", headers=headers).json()["tenant"] == "devleaps"
    elif who == "operator e-mail with a device token":
        me = client.get("/v1/me", headers=OPERATOR).json()
        device = Device(user_id=uuid.UUID(me["user_id"]))
        db.add(device)
        db.commit()
        headers = auth(
            issue_access_token(
                settings, user_id=uuid.UUID(me["user_id"]), device_id=device.id, tenant_id="devleaps"
            )
        )
    expected = 401 if who == "nobody" else 403
    for method, path in [
        ("GET", "/v1/operator/tenants"),
        ("GET", "/v1/operator/tenants/acme"),
        ("POST", "/v1/operator/tenants/acme/suspend"),
        ("POST", "/v1/operator/tenants/acme/reactivate"),
        ("POST", "/v1/operator/tenants/acme/export"),
        ("DELETE", "/v1/operator/tenants/acme?confirm=acme"),
        ("GET", "/v1/operator/telemetry-deletions"),
        ("POST", "/v1/operator/telemetry-deletions/run"),
        # The operator console (TEMPA-057).
        ("PATCH", "/v1/operator/tenants/acme/settings"),
        ("GET", "/v1/operator/tenants/acme/support"),
        ("GET", "/v1/operator/tenants/acme/support/nodes/team-platform/effective"),
        ("GET", "/v1/operator/health"),
    ]:
        body: dict[str, Any] | None = None
        if method == "POST" and path.endswith("tenants"):
            body = {"id": "x", "name": "X"}
        if method == "PATCH":
            body = {"entra_tenant_ids": [], "limits": {"decide_per_minute": 1}}
        response = client.request(method, path, headers=headers, json=body)
        assert response.status_code == expected, (path, response.text)
    db.expire_all()
    acme = db.get(Tenant, "acme")
    assert acme is not None and acme.status == "active"
    assert acme.platform_settings == {"entra_tenant_ids": [ACME_ENTRA_TENANT]}
    assert not audit_rows(db, "acme", "tenant.support_view")


# --- suspend and reactivate ------------------------------------------------------------------------------


def acme_requests(client: TestClient, world: dict[str, Any]) -> dict[str, Any]:
    """One request of acme through every entry point."""
    device = auth(world["devices"]["acme"])
    decide_body = event("Bash", {"command": "git status"}).model_dump(mode="json")
    telemetry = {
        "Authorization": f"Bearer {s.token(s.claims(tenant='acme'))}",
        "Content-Type": "application/json",
    }
    refresh = client.post(
        "/v1/device/token", data={"grant_type": "refresh_token", "refresh_token": world["refresh"]["acme"]}
    )
    if refresh.status_code == 200:
        world["refresh"]["acme"] = refresh.json()["refresh_token"]  # it rotates
    return {
        "entra": client.get("/v1/me", headers=ACME_OWNER),
        "decide": client.post("/v1/decide", json=decide_body, headers=device),
        "profile": client.get("/v1/profile", params={"harness": "claude-code"}, headers=device),
        "heartbeat": client.post("/v1/heartbeat", json={"cli_version": "0.1.0"}, headers=device),
        "mcp session": client.post("/v1/mcp/session", json={"endpoint": "company-docs"}, headers=device),
        "telemetry token": client.post("/v1/telemetry/token", json={}, headers=device),
        "refresh": refresh,
        "ingest": client.post("/v1/otlp/v1/logs", content=b"{}", headers=telemetry),
    }


def test_suspend_refuses_every_entry_point_and_reactivate_restores_them(
    client: TestClient, world: dict[str, Any], db: Session
) -> None:
    before = acme_requests(client, world)
    # Not refused (the profile and the MCP session answer 503 here: no signing key, no MCP credentials).
    assert {name: r.text for name, r in before.items() if r.status_code in (401, 403)} == {}

    response = client.post(
        "/v1/operator/tenants/acme/suspend", json={"reason": "unpaid invoice"}, headers=OPERATOR
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "suspended"
    assert response.json()["status_reason"] == "unpaid invoice"

    during = acme_requests(client, world)
    assert {name: r.status_code for name, r in during.items()} == {name: 403 for name in during}
    for name, r in during.items():
        assert "This Tempa organisation is suspended" in r.text, name
    assert during["refresh"].json()["error"] == "access_denied"
    # The Tempa MCP server authenticates every request as the caller (TEMPA-092): refused too.
    refused = client.post("/mcp", json={}, headers=MCP_HEADERS | ACME_OWNER)
    assert refused.status_code == 403 and "suspended" in refused.text
    # Nothing was lost, and the other tenant works as before.
    assert db.scalar(select(func.count()).select_from(User).where(User.tenant_id == "acme")) == 2
    assert client.get("/v1/me", headers=HOME_OWNER).status_code == 200
    assert client.get("/v1/me", headers=auth(world["devices"]["devleaps"])).status_code == 200

    response = client.post("/v1/operator/tenants/acme/reactivate", headers=OPERATOR)
    assert response.json()["status"] == "active" and response.json()["status_reason"] is None
    after = acme_requests(client, world)
    assert {name: r.text for name, r in after.items() if r.status_code in (401, 403)} == {}

    # Audited in both tenants; the reason stays with the operators.
    [suspended] = audit_rows(db, "acme", "tenant.suspend")
    assert suspended.details == {} and suspended.actor == OPERATOR_EMAIL
    [home] = audit_rows(db, "devleaps", "tenant.suspend")
    assert home.details == {"reason": "unpaid invoice"} and home.target == "acme"
    assert len(audit_rows(db, "acme", "tenant.reactivate")) == 1
    assert len(audit_rows(db, "devleaps", "tenant.reactivate")) == 1


def test_a_suspended_tenant_gets_no_device_sign_ins(
    client: TestClient, world: dict[str, Any], db: Session
) -> None:
    assert client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR).status_code == 200
    code = client.post("/v1/device/code", data={"device_name": "new-laptop"}).json()
    submitted = client.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    state = parse_qs(urlparse(submitted.headers["location"]).query)["state"][0]
    callback = client.get("/device/callback", params={"state": state, "code": "the-code"})
    assert callback.status_code == 403
    assert "suspended" in callback.text
    polled = client.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    )
    assert polled.json()["error"] == "authorization_pending"

    # An authorization approved just before the suspension is not turned into tokens.
    auth_row = db.scalar(
        select(DeviceAuthorization).where(DeviceAuthorization.user_code == code["user_code"])
    )
    assert auth_row is not None
    user = db.scalar(select(User).where(User.email == "dev@acme.example"))
    assert user is not None
    auth_row.status, auth_row.tenant_id, auth_row.user_id = "approved", "acme", user.id
    db.commit()
    polled = client.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": code["device_code"]}
    )
    assert polled.status_code == 403
    assert polled.json()["error"] == "access_denied"


def test_suspend_and_reactivate_rules(client: TestClient, world: dict[str, Any], db: Session) -> None:
    home = client.post("/v1/operator/tenants/devleaps/suspend", headers=OPERATOR)
    assert home.status_code == 400 and "home tenant" in home.text
    assert client.post("/v1/operator/tenants/nope/suspend", headers=OPERATOR).status_code == 404
    assert client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR).status_code == 200
    again = client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR)
    assert again.status_code == 200
    assert len(audit_rows(db, "acme", "tenant.suspend")) == 1  # nothing changed, nothing recorded
    tenant = db.get(Tenant, "acme")
    assert tenant is not None
    tenant.status = "deleting"
    db.commit()
    assert client.post("/v1/operator/tenants/acme/reactivate", headers=OPERATOR).status_code == 409


def test_a_suspended_tenant_syncs_no_config(
    world: dict[str, Any], db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenant_settings, "may_use_installation_token", lambda tenant_id, settings: True)
    acme = db.get(Tenant, "acme")
    assert acme is not None
    acme.platform_settings = acme.platform_settings | {"config_source": {"repo": "acme/tempa-config"}}
    db.commit()
    assert set(tenant_settings.config_sources(db, settings)) == {"devleaps", "acme"}
    acme.status = "suspended"
    db.commit()
    assert set(tenant_settings.config_sources(db, settings)) == {"devleaps"}


def test_the_ingest_status_cache(settings: Settings, db: Session) -> None:
    db.add(Tenant(id="acme", name="Acme", status="suspended"))
    db.commit()
    clock = [0.0]
    cache = StatusCache(clock=lambda: clock[0], ttl=30)
    assert cache.status(settings, "acme") == "suspended"
    assert cache.status(settings, "nobody") == "active"  # no row: active
    db.get(Tenant, "acme").status = "active"  # type: ignore[union-attr]
    db.commit()
    assert cache.status(settings, "acme") == "suspended"  # cached
    clock[0] = 31
    assert cache.status(settings, "acme") == "active"
    cache.forget("acme")
    broken = settings.model_copy(update={"database_url": "postgresql+psycopg://x:y@127.0.0.1:1/none"})
    assert StatusCache().status(broken, "acme") == "active"  # the database is down: ingest goes on


# --- export ------------------------------------------------------------------------------------------------


SECRET_COLUMNS = {
    "refresh_tokens": ["token_hash"],
    "device_authorizations": ["device_code_hash", "user_code", "oidc_state", "oidc_nonce", "pkce_verifier"],
}


def seed_secrets(db: Session, tenant: str) -> dict[str, str]:
    """Secret-like values in the tenant's rows that must never show up in an export."""
    user = db.scalar(select(User).where(User.tenant_id == tenant, User.email.like("dev@%")))
    assert user is not None
    values = {
        "device_code_hash": f"dch-{tenant}-0123456789",
        "user_code": f"UC{tenant[:2].upper()}-9876",
        "oidc_state": f"state-{tenant}-secret",
        "oidc_nonce": f"nonce-{tenant}-secret",
        "pkce_verifier": f"pkce-{tenant}-secret",
    }
    db.add(
        DeviceAuthorization(
            tenant_id=tenant,
            status="approved",
            user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            **values,
        )
    )
    node = db.scalar(select(Node).where(Node.tenant_id == tenant, Node.key == "team-platform"))
    assert node is not None
    invitation_hash = f"invitation-hash-{tenant}-0123456789"
    db.add(
        Invitation(
            tenant_id=tenant,
            node_id=node.id,
            email=f"new@{tenant}.example",
            role="developer",
            token_hash=invitation_hash,
            invited_by="someone",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    values["invitation token_hash"] = invitation_hash
    # A tenant secret (TEMPA-053): neither its sealed value nor its wrapped data key is ever exported.
    sealed, wrapped = f"sealed-{tenant}-secret-value", f"wrapped-{tenant}-data-key"
    db.add(
        TenantSecret(
            tenant_id=tenant,
            name="git_token",
            kind="git_token",
            ciphertext=sealed.encode(),
            wrapped_key=wrapped.encode(),
            kek_id="local-test",
            created_by="someone",
        )
    )
    values["secret ciphertext"], values["secret wrapped key"] = sealed, wrapped
    # An MCP OAuth connection (TEMPA-092): its code hash, PKCE challenge and refresh token hash stay out.
    client_id = f"tmc_lifecycle_{tenant}"
    if db.get(McpClient, client_id) is None:
        db.add(McpClient(id=client_id, name="Claude", redirect_uris=["https://claude.ai/cb"], scope="mcp"))
        db.flush()
    assert user.account_id is not None
    code_hash, challenge = f"mcp-code-hash-{tenant}-0123456789", f"mcp-challenge-{tenant}-0123456789"
    grant = McpGrant(
        tenant_id=tenant,
        user_id=user.id,
        account_id=user.account_id,
        client_id=client_id,
        provider="entra",
        scope="mcp offline_access",
        resource="https://tempa.test/mcp",
        status="active",
        code_hash=code_hash,
        code_challenge=challenge,
        redirect_uri="https://claude.ai/cb",
        code_expires_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    db.add(grant)
    db.flush()
    mcp_refresh = f"mcp-refresh-hash-{tenant}-0123456789"
    db.add(
        McpRefreshToken(
            tenant_id=tenant, grant_id=grant.id, token_hash=mcp_refresh, expires_at=grant.expires_at
        )
    )
    values |= {"mcp code_hash": code_hash, "mcp code_challenge": challenge, "mcp refresh": mcp_refresh}
    # A config token for CI (TEMPA-083): its hash stays out.
    token_hash = f"config-token-hash-{tenant}-0123456789"
    db.add(
        ConfigToken(
            tenant_id=tenant,
            name="ci",
            token_hash=token_hash,
            prefix=f"tct_{tenant}.abcd",
            created_by="someone",
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
    )
    values["config token_hash"] = token_hash
    # A person's sign-in to an MCP server (TEMPA-283): tokens, client secret and connect flow stay out.
    values |= seed_sign_in(db, tenant, user.id)
    db.commit()
    hashes = db.scalars(
        select(RefreshToken.token_hash).join(Device).join(User).where(User.tenant_id == tenant)
    ).all()
    return values | {f"refresh-{i}": h for i, h in enumerate(hashes)}


def export_of(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    assert "attachment" in response.headers["content-disposition"]
    data: dict[str, Any] = json.loads(response.content)
    return data


def test_the_operator_exports_everything_of_a_tenant_and_no_secret(
    client: TestClient, full: dict[str, Any], db: Session
) -> None:
    secrets, other_secrets = full["secrets"]["acme"], full["secrets"]["devleaps"]
    response = client.post("/v1/operator/tenants/acme/export", headers=OPERATOR)
    data = export_of(response)
    assert data["format"] == "tempa.tenant-export" and data["tenant"] == "acme"
    assert data["exported_by"] == OPERATOR_EMAIL
    assert "Telemetry is not part of the export" in data["telemetry"]
    tables = data["tables"]
    exported = [t.name for t in TENANT_TABLES if t.exported]
    assert list(tables) == [*exported[:4], "accounts", *exported[4:]]
    # Every row of the tenant, nothing of the other tenant.
    for table in TENANT_TABLES:
        if not table.exported:
            assert table.name not in tables
            continue
        count = db.scalar(select(func.count()).select_from(table.model).where(table.rows_of("acme")))
        assert len(tables[table.name]) == count and count, table.name
    people = {"owner@acme.example", "dev@acme.example", "both@example.com"}
    assert {u["email"] for u in tables["users"]} == people
    assert {a["email"] for a in tables["accounts"]} == people
    assert {
        r["tenant_id"] for t in ("nodes", "repos", "users", "kill_list", "audit_log") for r in tables[t]
    } == {"acme"}
    body = response.text
    # None of the home tenant's own people (both@example.com is in both tenants).
    assert "owner@example.com" not in body and "dev@example.com" not in body
    # Secrets: never, not even hashed; the config snapshot neither.
    for value in [*secrets.values(), *other_secrets.values()]:
        assert value not in body
    assert "snapshot" not in tables["config_versions"][0]
    assert set(data["omitted"]) == {
        "tenants",
        "invitations",
        "refresh_tokens",
        "config_versions",
        "device_authorizations",
        "tenant_secrets",
        "mcp_grants",
        "mcp_refresh_tokens",
        "mcp_oauth_clients",
        "mcp_user_connections",
        "mcp_connect_states",
        "policy_modules",
        "config_tokens",
        "decide_tally",
    }
    assert "status_reason" not in tables["tenants"][0]
    [secret] = tables["tenant_secrets"]
    assert secret["name"] == "git_token" and not {"ciphertext", "wrapped_key"} & set(secret)
    # Audited in both tenants.
    assert len(audit_rows(db, "acme", "tenant.export")) == 1
    assert len(audit_rows(db, "devleaps", "tenant.export")) == 1


def test_a_platform_owner_exports_their_own_tenant(
    client: TestClient, world: dict[str, Any], db: Session
) -> None:
    data = export_of(client.get("/v1/tenant/export", headers=ACME_OWNER))
    assert data["tenant"] == "acme" and data["exported_by"] == "owner@acme.example"
    assert {r["tenant_id"] for r in data["tables"]["nodes"]} == {"acme"}
    [entry] = audit_rows(db, "acme", "tenant.export")
    assert entry.actor == "owner@acme.example"
    assert audit_rows(db, "devleaps", "tenant.export") == []
    assert client.get("/v1/tenant/export", headers=ACME_DEV).status_code == 403
    assert client.post("/v1/operator/tenants/nope/export", headers=OPERATOR).status_code == 404


def test_the_export_streams(
    world: dict[str, Any], db: Session, owner_engine: Engine, monkeypatch: Any
) -> None:
    for i in range(300):
        audit.record(db, tenant_id="acme", actor=f"a{i}", action=audit.Action.LOGIN)
    db.commit()
    monkeypatch.setattr(lifecycle, "CHUNK", 1024)
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        chunks = list(lifecycle.export_tenant(session, "acme", "me"))
    assert len(chunks) > 10 and all(len(c) < 4096 for c in chunks)
    data = json.loads(b"".join(chunks))
    assert len(data["tables"]["audit_log"]) >= 300


def test_the_export_sees_only_the_bound_tenant(world: dict[str, Any], owner_engine: Engine) -> None:
    """Row-level security keeps the other tenant out even if a condition were wrong."""
    with Session(owner_engine) as session:
        bind_tenant(session, "devleaps")
        data = json.loads(b"".join(lifecycle.export_tenant(session, "acme", "me")))
    assert all(rows == [] for rows in data["tables"].values())


def test_every_table_is_covered() -> None:
    """A new table must say where its tenant's rows are (TENANT_TABLES) or why it has none (GLOBAL_TABLES),
    and every column of an exported table is exported or omitted for a reason."""
    names = [t.name for t in TENANT_TABLES]
    assert len(names) == len(set(names))
    assert set(names) | set(GLOBAL_TABLES) == set(Base.metadata.tables)
    assert not set(names) & set(GLOBAL_TABLES)
    for table in TENANT_TABLES:
        columns = {c.name for c in table.model.__table__.columns}
        assert set(table.omit) <= columns, table.name
        assert table.exported or table.why_not_exported, table.name
    # Parents before children: the delete walks the list backwards.
    position = {name: i for i, name in enumerate(names)}
    for table in TENANT_TABLES:
        for fk in table.model.__table__.foreign_keys:
            parent = fk.column.table.name
            if parent in position and parent != table.name and not fk.constraint.use_alter:  # type: ignore[union-attr]
                assert position[parent] < position[table.name], (table.name, parent)


# --- delete ------------------------------------------------------------------------------------------------


def counts(db: Session, tenant: str) -> dict[str, int]:
    """Rows of `tenant` in every tenant table, selected independently of the lifecycle module."""
    db.expire_all()
    users = select(User.id).where(User.tenant_id == tenant)
    versions = select(ConfigVersion.id).where(ConfigVersion.tenant_id == tenant)
    devices = select(Device.id).where(Device.user_id.in_(users))
    filters: dict[type[Base], Any] = {
        Tenant: Tenant.id == tenant,
        Node: Node.tenant_id == tenant,
        Repo: Repo.tenant_id == tenant,
        User: User.tenant_id == tenant,
        Member: Member.user_id.in_(users),
        Device: Device.user_id.in_(users),
        RefreshToken: RefreshToken.device_id.in_(devices),
        ConfigBlob: ConfigBlob.tenant_id == tenant,
        ConfigBundle: ConfigBundle.tenant_id == tenant,
        ConfigVersion: ConfigVersion.tenant_id == tenant,
        ConfigDraft: ConfigDraft.tenant_id == tenant,
        ConfigRollout: ConfigRollout.tenant_id == tenant,
        ConfigKillSwitch: ConfigKillSwitch.tenant_id == tenant,
        ConfigDraftApproval: ConfigDraftApproval.tenant_id == tenant,
        ExceptionRequest: ExceptionRequest.tenant_id == tenant,
        LibrarySubscription: LibrarySubscription.tenant_id == tenant,
        ConfigSyncRun: ConfigSyncRun.tenant_id == tenant,
        ConfigToken: ConfigToken.tenant_id == tenant,
        UsageDaily: UsageDaily.tenant_id == tenant,
        DecideTally: DecideTally.tenant_id == tenant,
        BillingAccount: BillingAccount.tenant_id == tenant,
        BillingSeatReport: BillingSeatReport.tenant_id == tenant,
        BillingNotice: BillingNotice.tenant_id == tenant,
        BillingInvoice: BillingInvoice.tenant_id == tenant,
        Asset: Asset.tenant_id == tenant,
        Assignment: Assignment.config_version_id.in_(versions),
        Profile: Profile.user_id.in_(users),
        PolicyModule: PolicyModule.tenant_id == tenant,
        KillListEntry: KillListEntry.tenant_id == tenant,
        Invitation: Invitation.tenant_id == tenant,
        TenantDomain: TenantDomain.tenant_id == tenant,
        JoinRequest: JoinRequest.tenant_id == tenant,
        DirectoryRequest: DirectoryRequest.tenant_id == tenant,
        TenantSecret: TenantSecret.tenant_id == tenant,
        DeviceAuthorization: DeviceAuthorization.tenant_id == tenant,
        McpGrant: McpGrant.tenant_id == tenant,
        McpRefreshToken: McpRefreshToken.tenant_id == tenant,
        McpOAuthClient: McpOAuthClient.tenant_id == tenant,
        McpUserConnection: McpUserConnection.tenant_id == tenant,
        McpConnectState: McpConnectState.tenant_id == tenant,
        AuditForwarding: AuditForwarding.tenant_id == tenant,
        NotificationEvent: NotificationEvent.tenant_id == tenant,
        NotificationDelivery: NotificationDelivery.tenant_id == tenant,
        NotificationSetting: NotificationSetting.tenant_id == tenant,
        TenantBranding: TenantBranding.tenant_id == tenant,
        DecisionTrail: DecisionTrail.tenant_id == tenant,
        DecisionTrailSegment: DecisionTrailSegment.tenant_id == tenant,
        DecisionTrailSession: DecisionTrailSession.tenant_id == tenant,
        DecisionTrailSessionPart: DecisionTrailSessionPart.tenant_id == tenant,
        DecisionTrailCommit: DecisionTrailCommit.tenant_id == tenant,
        DecisionTrailPullCommits: DecisionTrailPullCommits.tenant_id == tenant,
        GitConnection: GitConnection.tenant_id == tenant,
        TrailCheckRepo: TrailCheckRepo.tenant_id == tenant,
        TrailCheckPull: TrailCheckPull.tenant_id == tenant,
        TrailCheckResult: TrailCheckResult.tenant_id == tenant,
        TrailDeclaration: TrailDeclaration.tenant_id == tenant,
        AuditLog: AuditLog.tenant_id == tenant,
    }
    assert {m.__tablename__ for m in filters} == {t.name for t in TENANT_TABLES}
    return {
        str(m.__tablename__): db.scalar(select(func.count()).select_from(m).where(where)) or 0
        for m, where in filters.items()
    }


@pytest.fixture
def full(world: dict[str, Any], db: Session, client: TestClient) -> dict[str, Any]:
    """Rows in every tenant table of both tenants (profiles, assets, assignments, device authorizations), and
    a person with users in both tenants on one account."""
    secrets: dict[str, dict[str, str]] = {}
    for tenant in ("devleaps", "acme"):
        secrets[tenant] = seed_secrets(db, tenant)
        version = db.scalar(select(ConfigVersion).where(ConfigVersion.tenant_id == tenant))
        node = db.scalar(select(Node).where(Node.tenant_id == tenant, Node.key == "team-platform"))
        user = db.scalar(select(User).where(User.tenant_id == tenant, User.email.like("dev@%")))
        assert version is not None and node is not None and user is not None
        db.add(
            Asset(
                tenant_id=tenant,
                config_version_id=version.id,
                kind="skill",
                name="s",
                version="1",
                content_hash="x",
            )
        )
        db.add(
            Assignment(config_version_id=version.id, node_id=node.id, setting_key="x", mode="open", value={})
        )
        db.add(
            Profile(user_id=user.id, repo="", harness="claude-code", config_version_id=version.id, body={})
        )
        db.add(
            PolicyModule(
                tenant_id=tenant, source_hash="0" * 64, opa="1.22.0", entrypoints=[], error="rejected"
            )
        )
        draft = ConfigDraft(
            tenant_id=tenant,
            title="draft",
            base_version_id=version.id,
            bundle_id=version.bundle_id or "sha256:none",
            created_by="x",
        )
        db.add(draft)
        db.flush()
        db.add(ConfigDraftApproval(tenant_id=tenant, draft_id=draft.id, revision=1, approver="x"))
        db.add(NotificationEvent(tenant_id=tenant, kind="draft_decided", subject=str(draft.id), period="p"))
        db.add(
            NotificationDelivery(
                tenant_id=tenant,
                kind="draft_decided",
                subject=str(draft.id),
                period="p",
                user_id=user.id,
                mail_subject="m",
                body="b",
            )
        )
        db.add(NotificationSetting(user_id=user.id, tenant_id=tenant, digest_day=2))
        seed_trail(db, tenant, user.id)
        seed_session_trail(db, tenant, user.id)
        seed_trail_check(db, tenant, user.id)
        db.add(
            TenantBranding(
                tenant_id=tenant,
                display_name=f"{tenant} brand",
                accent="#1a6dff",
                logo_light=b"\x89PNG\r\n\x1a\n" + tenant.encode(),
                logo_light_type="image/png",
                updated_by="seed",
            )
        )
        db.add(
            ExceptionRequest(
                tenant_id=tenant,
                requester_id=user.id,
                decision_id="d" * 32,
                decided_at=datetime.now(UTC),
                tool="Bash",
                verdict="deny",
                policy_ids=["universal"],
                rule_key="Bash:universal",
                node="team-platform",
                reason="r",
                status="drafted",
                draft_id=draft.id,
            )
        )
        db.add(
            LibrarySubscription(
                tenant_id=tenant,
                node_id="team-platform",
                pack_id="python-basics",
                version="1.0.0",
                draft_id=draft.id,
                created_by="x",
            )
        )
        db.add(ConfigSyncRun(tenant_id=tenant, trigger="webhook", outcome="queued", delivery_id="d-1"))
        db.add(ConfigRollout(tenant_id=tenant, version_id=version.id, nodes=["team-data"], created_by="x"))
        db.add(
            ConfigKillSwitch(
                tenant_id=tenant,
                node="team-data",
                mode="last_good",
                fallback_version_id=version.id,
                reason="r",
                created_by="x",
            )
        )
        db.add(UsageDaily(tenant_id=tenant, day=date(2026, 11, 1), metric="decide_calls", value=3))
        db.add(DecideTally(tenant_id=tenant, day=date(2026, 11, 1), user_hash="0" * 32, calls=3))
        db.add(
            BillingAccount(tenant_id=tenant, stripe_customer_id=f"cus_{tenant}", subscription_status="active")
        )
        db.add(
            BillingSeatReport(
                tenant_id=tenant,
                month=date(2026, 10, 1),
                active_developers=3,
                quantity=3,
                subscription_id=f"sub_{tenant}",
                status="reported",
            )
        )
        db.add(
            BillingNotice(
                tenant_id=tenant, kind="payment_failed", reference=f"in_{tenant}", subject="s", body="b"
            )
        )
        db.add(
            BillingInvoice(
                id=f"in_{tenant}",
                tenant_id=tenant,
                currency="eur",
                amount_paid=300,
                revenue=300,
                paid_at=datetime.now(UTC),
            )
        )
        domain = TenantDomain(
            tenant_id=tenant, domain=f"{tenant}.example", token="t", status="verified", created_by="x"
        )
        db.add(domain)
        db.flush()
        db.add(
            JoinRequest(
                tenant_id=tenant, user_id=user.id, domain_id=domain.id, email=user.email, node_id=node.id
            )
        )
        db.add(
            DirectoryRequest(
                tenant_id=tenant, partner_id="partner", directory=GLOBEX_DIRECTORY, requested_by="x"
            )
        )
        db.add(
            AuditForwarding(
                tenant_id=tenant,
                kind="webhook",
                url="https://siem.example.com/tempa",
                secret_name="audit_webhook_secret",
                created_by="x",
                updated_by="x",
            )
        )
    # One person in both tenants: the account and its identities must survive acme's deletion.
    shared = Account(email="both@example.com")
    db.add(shared)
    db.flush()
    db.add(Identity(account_id=shared.id, provider="entra", subject="x/both", email="both@example.com"))
    for tenant in ("devleaps", "acme"):
        db.add(
            User(tenant_id=tenant, subject=f"both-{tenant}", email="both@example.com", account_id=shared.id)
        )
    db.commit()
    for tenant in ("devleaps", "acme"):
        assert all(counts(db, tenant).values()), counts(db, tenant)
    acme_accounts = set(db.scalars(select(User.account_id).where(User.tenant_id == "acme")))
    return {"shared": shared.id, "acme_accounts": acme_accounts - {shared.id}, "secrets": secrets}


def purge_job(owner_engine: Engine) -> list[lifecycle.Purged]:
    """The purge job as it runs in the cluster: the schema owner, no minimum age (TEMPA-227)."""
    with Session(owner_engine) as session:
        return lifecycle.purge_deleted_tenants(session, home="devleaps", min_age=timedelta(0))


def test_delete_removes_every_row_of_the_tenant_and_nothing_else(
    client: TestClient, app: FastAPI, full: dict[str, Any], db: Session, owner_engine: Engine
) -> None:
    writer = FakeWriter()
    app.dependency_overrides[get_telemetry_writer] = lambda: writer
    assert client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR).status_code == 200
    home_before = counts(db, "devleaps")
    acme_before = counts(db, "acme")
    acme_identities = db.scalar(
        select(func.count()).select_from(Identity).where(Identity.account_id.in_(full["acme_accounts"]))
    )

    response = client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["telemetry"] == "deleted" and writer.deleted == ["acme"]
    assert body["audit_log"] == "pending"
    kept = {"tenants", "audit_log"}  # the purge job's (TEMPA-227)
    assert body["deleted"] == {k: v for k, v in acme_before.items() if k not in kept} | {
        "accounts": len(full["acme_accounts"]),
        "identities": acme_identities,
    }
    assert counts(db, "acme") == {name: (acme_before[name] if name in kept else 0) for name in acme_before}
    acme = client.get("/v1/operator/tenants/acme", headers=OPERATOR)
    assert acme.status_code == 200 and acme.json()["status"] == "deleting"

    assert purge_job(owner_engine) == [lifecycle.Purged("acme", acme_before["audit_log"], True)]
    assert counts(db, "acme") == {name: 0 for name in acme_before}
    home_after = counts(db, "devleaps")
    # The home tenant only gained the operator's own audit entries (the delete and the telemetry deletion)
    # and the purge job's.
    assert home_after == home_before | {"audit_log": home_before["audit_log"] + 3}
    assert len(audit_rows(db, "devleaps", "tenant.audit_purge")) == 1
    assert [r.action for r in audit_rows(db, "devleaps", "tenant.delete")] == ["tenant.delete"]
    [deleted] = audit_rows(db, "devleaps", "tenant.delete")
    assert deleted.target == "acme" and deleted.details["rows"]["users"] == acme_before["users"]
    assert "acme.example" not in json.dumps(deleted.details)
    assert len(audit_rows(db, "devleaps", "telemetry.delete")) == 1
    assert audit.verify(db).ok  # the home tenant's chain is intact

    # Accounts: the shared one stays, the ones only acme used are gone with their identities.
    assert db.get(Account, full["shared"]) is not None
    assert (
        db.scalar(select(func.count()).select_from(Identity).where(Identity.account_id == full["shared"]))
        == 1
    )
    assert (
        db.scalar(select(func.count()).select_from(Account).where(Account.id.in_(full["acme_accounts"]))) == 0
    )
    assert (
        db.scalar(
            select(func.count()).select_from(Identity).where(Identity.account_id.in_(full["acme_accounts"]))
        )
        == 0
    )
    job = db.scalar(select(TelemetryDeletion).where(TelemetryDeletion.tenant_id == "acme"))
    assert job is not None and job.completed_at is not None and job.requested_by == OPERATOR_EMAIL

    # Nothing of acme works any more, and its directory is free again.
    assert client.get("/v1/me", headers=ACME_OWNER).status_code == 403
    assert client.get("/v1/operator/tenants/acme", headers=OPERATOR).status_code == 404


def test_delete_preconditions(client: TestClient, world: dict[str, Any], db: Session) -> None:
    active = client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR)
    assert active.status_code == 409 and "suspend" in active.text
    client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR)
    for params in ({}, {"confirm": "ACME"}, {"confirm": "devleaps"}):
        refused = client.delete("/v1/operator/tenants/acme", params=params, headers=OPERATOR)
        assert refused.status_code == 400 and "confirm" in refused.text
    home = client.delete("/v1/operator/tenants/devleaps", params={"confirm": "devleaps"}, headers=OPERATOR)
    assert home.status_code == 400 and "home tenant" in home.text
    assert (
        client.delete("/v1/operator/tenants/nope", params={"confirm": "nope"}, headers=OPERATOR).status_code
        == 404
    )
    assert db.get(Tenant, "acme") is not None


def test_a_half_done_delete_can_be_repeated(client: TestClient, world: dict[str, Any], db: Session) -> None:
    tenant = db.get(Tenant, "acme")
    assert tenant is not None
    tenant.status = "deleting"  # a delete that failed after marking the tenant
    db.commit()
    assert (
        client.get("/v1/me", headers=ACME_OWNER).json()["detail"]
        == "This Tempa organisation is being deleted."
    )
    response = client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR)
    assert response.status_code == 200, response.text
    assert counts(db, "acme")["nodes"] == 0
    assert counts(db, "acme")["tenants"] == 1  # until the purge job
    assert client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR).is_success


def test_without_a_writer_the_telemetry_deletion_stays_pending(
    client: TestClient, app: FastAPI, world: dict[str, Any], db: Session, owner_engine: Engine
) -> None:
    client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR)
    response = client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR)
    assert response.json()["telemetry"] == "pending"
    pending = client.get(
        "/v1/operator/telemetry-deletions", params={"pending": True}, headers=OPERATOR
    ).json()
    [job] = pending["deletions"]
    assert (
        job["tenant"] == "acme" and job["status"] == "pending" and "no telemetry writer" in job["last_error"]
    )
    assert client.post("/v1/operator/telemetry-deletions/run", headers=OPERATOR).status_code == 503
    # The tenant id stays taken until its telemetry is gone (creating tenants: the cloud module's tests).
    assert id_taken(db, "acme")

    failing = FakeWriter(fail=True)
    app.dependency_overrides[get_telemetry_writer] = lambda: failing
    [job] = client.post("/v1/operator/telemetry-deletions/run", headers=OPERATOR).json()["deletions"]
    assert job["status"] == "pending" and job["attempts"] == 1 and "ConnectError" in job["last_error"]

    writer = FakeWriter()
    app.dependency_overrides[get_telemetry_writer] = lambda: writer
    [job] = client.post("/v1/operator/telemetry-deletions/run", headers=OPERATOR).json()["deletions"]
    assert job["status"] == "deleted" and writer.deleted == ["acme"]
    assert client.get(
        "/v1/operator/telemetry-deletions", params={"pending": True}, headers=OPERATOR
    ).json() == {"deletions": []}
    # The tenant row stays (status `deleting`) until the purge job erased its audit log (TEMPA-227).
    assert "being deleted" in (id_taken(db, "acme") or "")
    purge_job(owner_engine)
    assert id_taken(db, "acme") is None


def id_taken(db: Session, tenant_id: str) -> str | None:
    """Why a new tenant cannot have the id (`lifecycle.refuse_taken_id`), or None when it is free."""
    db.expire_all()
    try:
        lifecycle.refuse_taken_id(db, tenant_id)
    except lifecycle.Conflict as exc:
        return str(exc)
    return None


def test_the_clickhouse_writer_deletes_from_every_otel_table() -> None:
    writer = ClickHouseWriter("http://ch", "w", "p", "tempa")
    statements = writer.statements("acme")
    assert len(statements) == 10
    assert statements[0] == "ALTER TABLE otel_logs DELETE WHERE ResourceAttributes['tempa.tenant'] = 'acme'"
    # The rollups (#674, the asks report's #679) last, by their own tenant column.
    assert statements[-4:] == [
        "ALTER TABLE rollup_session_days DELETE WHERE tenant = 'acme'",
        "ALTER TABLE rollup_decision_days DELETE WHERE tenant = 'acme'",
        "ALTER TABLE rollup_ask_calls DELETE WHERE tenant = 'acme'",
        "ALTER TABLE rollup_answer_calls DELETE WHERE tenant = 'acme'",
    ]
    with pytest.raises(ValueError):
        writer.statements("acme' OR 1=1 --")


def test_telemetry_deletions_are_system_only(
    world: dict[str, Any], db: Session, owner_engine: Engine
) -> None:
    db.add(TelemetryDeletion(tenant_id="acme", requested_by="x"))
    db.commit()
    for tenant in ("devleaps", "acme"):
        with Session(owner_engine) as session:
            bind_tenant(session, tenant)
            assert session.scalar(select(func.count()).select_from(TelemetryDeletion)) == 0


# --- the audit log purge -----------------------------------------------------------------------------------


@pytest.fixture
def logged(db: Session) -> Iterator[None]:
    for tenant in ("devleaps", "acme"):
        db.add(Tenant(id=tenant, name=tenant))
        audit.record(db, tenant_id=tenant, actor="a", action=audit.Action.LOGIN)
    db.commit()
    yield


def refused_as_owner(owner_engine: Engine, sql: str) -> None:
    """The append-only trigger, which stops even the schema owner (tempa-api's app role has no grant for it at
    all, TEMPA-172)."""
    with owner_engine.connect() as conn:
        conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(text(sql))
        conn.rollback()


def test_only_the_purge_deletes_audit_rows_and_only_of_a_tenant_being_deleted(
    logged: None, db: Session, owner_engine: Engine
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        db.execute(text("DELETE FROM audit_log WHERE tenant_id = 'acme'"))  # the app role
    db.rollback()
    refused_as_owner(owner_engine, "DELETE FROM audit_log WHERE tenant_id = 'acme'")
    with pytest.raises(DBAPIError, match="permission denied for function"):
        db.execute(text("SELECT purge_tenant_audit_log('acme')"))  # the app role (TEMPA-227)
    db.rollback()
    with owner_engine.connect() as conn:
        conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
        with pytest.raises(DBAPIError, match="not being deleted"):
            conn.execute(text("SELECT purge_tenant_audit_log('acme')"))
        conn.rollback()
    db.execute(text("UPDATE tenants SET status = 'deleting' WHERE id = 'acme'"))
    db.commit()
    with owner_engine.begin() as conn:
        conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
        assert conn.scalar(text("SELECT purge_tenant_audit_log('acme')")) == 1
    # The mark is gone again, and it never covered another tenant's rows.
    refused_as_owner(owner_engine, "DELETE FROM audit_log WHERE tenant_id = 'devleaps'")
    refused_as_owner(owner_engine, "UPDATE audit_log SET actor = 'x'")
    db.expire_all()
    assert set(db.scalars(select(AuditLog.tenant_id))) == {"devleaps"}
