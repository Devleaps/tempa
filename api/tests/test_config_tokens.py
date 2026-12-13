"""Config tokens for CI and the config check (TEMPA-083): a platform owner makes a token that may only
validate, draft and publish its own tenant's config; `POST /v1/config/uploads/check` validates and diffs a
package without a draft.

devleaps (home) and acme with live configs and acme's platform owner come from tests/test_git_source.py's
`acme_owner`.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, ConfigToken, ConfigVersion, Tenant
from tempa_api.services import config_tokens
from tests import test_mcp_server as mcp
from tests.test_git_source import ACME_OWNER, DEVLEAPS_OWNER, LEAD
from tests.test_git_source import acme_owner as acme_owner  # noqa: F401 (the fixture)
from tests.test_library import tar_gz
from tests.test_tenant_isolation import acme_config

GZIP = {"Content-Type": "application/gzip"}


def make_token(client: TestClient, name: str = "gitlab-ci", **body: Any) -> dict[str, Any]:
    response = client.post("/v1/tenant/config-tokens", json={"name": name} | body, headers=ACME_OWNER)
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def package(tmp_path: Path, change: str | None = None) -> bytes:
    """acme's config as a tar.gz; `change` adds a line to tenant.yaml's name."""
    root = acme_config(tmp_path / f"pkg-{change or 'same'}")
    if change is not None:
        tenant = root / "tenant.yaml"
        tenant.write_text(tenant.read_text().replace("name: Acme", f"name: Acme {change}"))
    return tar_gz(root, top=None)


def broken(tmp_path: Path) -> bytes:
    root = acme_config(tmp_path / "broken")
    (root / "tenant.yaml").write_text("id: acme\nname: [unclosed\n")
    return tar_gz(root, top=None)


# --- making and managing tokens ---------------------------------------------------------------------------


def test_a_platform_owner_makes_a_token_shown_once(client: TestClient, acme_owner: None, db: Session) -> None:
    response = client.post(
        "/v1/tenant/config-tokens", json={"name": "gitlab-ci", "expires_in_days": 30}, headers=ACME_OWNER
    )
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    token = body["token"]
    assert token.startswith("tct_acme.") and len(token) > 40
    meta = body["config_token"]
    assert meta["name"] == "gitlab-ci" and meta["state"] == "active"
    assert meta["permissions"] == ["config.read", "config.edit", "config.publish"]
    assert token.startswith(meta["prefix"]) and len(meta["prefix"]) < 20
    # Never again: not in the list, not in the database, not in the audit log.
    listed = client.get("/v1/tenant/config-tokens", headers=ACME_OWNER)
    assert listed.status_code == 200 and token not in listed.text
    assert [t["name"] for t in listed.json()["tokens"]] == ["gitlab-ci"]
    row = db.scalar(select(ConfigToken))
    assert row is not None and row.token_hash == config_tokens.digest(token) and token not in row.token_hash
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "config_token.create"))
    assert entry.actor == "owner@acme.example" and token not in json.dumps(entry.details)


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"name": "Has Spaces"}, 422),
        ({"name": "ci", "expires_in_days": 0}, 422),
        ({"name": "ci", "expires_in_days": 366}, 422),
        ({"name": "ci", "scopes": ["tenant.settings"]}, 422),
    ],
)
def test_token_requests_are_validated(
    client: TestClient, acme_owner: None, body: dict[str, Any], status: int
) -> None:
    assert client.post("/v1/tenant/config-tokens", json=body, headers=ACME_OWNER).status_code == status


def test_only_platform_owners_manage_tokens(client: TestClient, acme_owner: None) -> None:
    assert client.post("/v1/tenant/config-tokens", json={"name": "ci"}, headers=LEAD).status_code == 403
    assert client.get("/v1/tenant/config-tokens", headers=LEAD).status_code == 403
    token = make_token(client)["token"]
    # A config token cannot make more tokens or see them.
    assert (
        client.post("/v1/tenant/config-tokens", json={"name": "x"}, headers=bearer(token)).status_code == 403
    )
    assert client.get("/v1/tenant/config-tokens", headers=bearer(token)).status_code == 403
    # One live token per name.
    again = client.post("/v1/tenant/config-tokens", json={"name": "gitlab-ci"}, headers=ACME_OWNER)
    assert again.status_code == 409 and "revoke it first" in again.json()["detail"]


# --- what a token may do ---------------------------------------------------------------------------------


def test_a_token_validates_diffs_and_pushes_the_config(
    client: TestClient, acme_owner: None, db: Session, tmp_path: Path
) -> None:
    token = make_token(client)["token"]
    same = client.post("/v1/config/uploads/check", content=package(tmp_path), headers=bearer(token) | GZIP)
    assert same.status_code == 200, same.text
    body = same.json()
    assert body["valid"] is True and body["errors"] == 0
    assert body["summary"] == {"added": 0, "removed": 0, "changed": 0}

    changed = package(tmp_path, change="Corp")
    diff = client.post("/v1/config/uploads/check", content=changed, headers=bearer(token) | GZIP).json()
    assert diff["valid"] is True and diff["summary"]["changed"] == 1
    [file] = [f for f in diff["files"] if f["status"] == "changed"]
    assert file["path"] == "tenant.yaml" and "Acme Corp" in file["diff"]
    assert diff["against"]["ref"] == "acme-1"

    invalid = client.post("/v1/config/uploads/check", content=broken(tmp_path), headers=bearer(token) | GZIP)
    assert invalid.status_code == 200 and invalid.json()["valid"] is False
    assert invalid.json()["issues"][0]["file"] == "tenant.yaml"

    # Push: upload (a draft) and publish it.
    uploaded = client.post(
        "/v1/config/uploads", params={"title": "CI push"}, content=changed, headers=bearer(token) | GZIP
    )
    assert uploaded.status_code == 201, uploaded.text
    draft = uploaded.json()
    published = client.post(f"/v1/config/drafts/{draft['id']}/publish", json={}, headers=bearer(token))
    assert published.status_code == 200, published.text
    tenant = db.get(Tenant, "acme")
    db.refresh(tenant)
    live = db.get(ConfigVersion, tenant.live_config_version_id) if tenant else None
    assert live is not None and live.created_by == "config-token:gitlab-ci"
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "config.publish")).all()[-1]
    assert (entry.tenant_id, entry.actor) == ("acme", "config-token:gitlab-ci")
    row = db.scalar(select(ConfigToken))
    db.refresh(row)
    assert row is not None and row.last_used_at is not None


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/tenant/settings"),
        ("GET", "/v1/audit"),
        ("GET", "/v1/tenant/secrets"),
        ("POST", "/v1/config/rollback"),
        ("POST", "/v1/kill-list"),
        ("POST", "/v1/config/sync"),
        ("GET", "/v1/nodes/team-platform/members"),
        ("GET", "/v1/operator/tenants"),
    ],
)
def test_a_token_may_do_nothing_but_the_config(
    client: TestClient, acme_owner: None, method: str, path: str
) -> None:
    token = make_token(client)["token"]
    response = client.request(method, path, headers=bearer(token), json={})
    assert response.status_code in (403, 422), (path, response.status_code, response.text)
    assert response.status_code != 200
    # What it may do: read the versions.
    assert client.get("/v1/config/versions", headers=bearer(token)).status_code == 200


def test_a_token_works_in_its_own_tenant_only(
    client: TestClient, acme_owner: None, db: Session, tmp_path: Path
) -> None:
    token = make_token(client)["token"]
    other = client.get("/v1/config/versions", headers=bearer(token) | {"X-Tempa-Tenant": "devleaps"})
    assert other.status_code == 403
    # The same secret claimed for another tenant: not found there (row-level security), so refused.
    forged = token.replace("tct_acme.", "tct_devleaps.", 1)
    assert client.get("/v1/config/versions", headers=bearer(forged)).status_code == 401
    assert client.get("/v1/config/versions", headers=bearer("tct_acme.nope")).status_code == 401
    assert client.get("/v1/config/versions", headers=bearer(token + "x")).status_code == 401
    # devleaps' owner sees none of acme's tokens.
    assert client.get("/v1/tenant/config-tokens", headers=DEVLEAPS_OWNER).json() == {"tokens": []}


def test_the_mcp_server_refuses_a_config_token(client: TestClient, acme_owner: None) -> None:
    token = make_token(client)["token"]
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}
    response = client.post("/mcp", json=init, headers=mcp.HEADERS | bearer(token))
    assert response.status_code == 401


def test_a_revoked_or_expired_token_is_refused(client: TestClient, acme_owner: None, db: Session) -> None:
    made = make_token(client)
    token, token_id = made["token"], made["config_token"]["id"]
    assert client.get("/v1/config/versions", headers=bearer(token)).status_code == 200
    revoked = client.post(f"/v1/tenant/config-tokens/{token_id}/revoke", headers=ACME_OWNER)
    assert revoked.status_code == 200 and revoked.json()["config_token"]["state"] == "revoked"
    refused = client.get("/v1/config/versions", headers=bearer(token))
    assert refused.status_code == 401 and "revoked or expired" in refused.json()["detail"]
    assert client.post(f"/v1/tenant/config-tokens/{token_id}/revoke", headers=ACME_OWNER).status_code == 409
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "config_token.revoke"))
    assert entry.target == "gitlab-ci"
    # The name is free again; an expired token is refused like a revoked one.
    fresh = make_token(client)
    row = db.scalar(select(ConfigToken).where(ConfigToken.revoked_at.is_(None)))
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert client.get("/v1/config/versions", headers=bearer(fresh["token"])).status_code == 401
    listed = client.get("/v1/tenant/config-tokens", headers=ACME_OWNER).json()["tokens"]
    assert {t["state"] for t in listed} == {"revoked", "expired"}


def test_the_check_needs_config_read(client: TestClient, acme_owner: None, tmp_path: Path) -> None:
    from tests.auth_helpers import ACME_ENTRA_TENANT, auth, entra_token

    developer = auth(entra_token("dev@acme.example", [], tenant=ACME_ENTRA_TENANT))
    response = client.post("/v1/config/uploads/check", content=package(tmp_path), headers=developer | GZIP)
    assert response.status_code == 403
    nothing = client.post("/v1/config/uploads/check", content=b"not an archive", headers=ACME_OWNER | GZIP)
    assert nothing.status_code == 422
