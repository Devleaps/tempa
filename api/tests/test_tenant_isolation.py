"""Two tenants on one installation (TEMPA-050): a caller of one tenant never reads or changes the other's.

`devleaps` is the home tenant (the installation's own Entra directory); `acme` is a fictional second tenant
whose Entra directory is mapped to it through its tenant settings. Both run the same config tree, so node keys
collide on purpose: every lookup by key must stay inside the caller's tenant. These are route-level tests; the
app runs under row-level security (TEMPA-051), whose own tests are in tests/test_rls.py.
"""

import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Device, KillListEntry, Tenant, User
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tempa_api.tenancy import tenant_for_entra
from tests import telemetry_samples as s
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, DirectoriesVerifier, auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config

SECRET = "test-token-secret-0123456789abcdef-xyz"
TENANTS = ("devleaps", "acme")


@dataclass(frozen=True)
class Side:
    tenant: str
    directory: str
    domain: str
    sha: str

    def token(self, who: str, groups: list[str]) -> str:
        return entra_token(f"{who}@{self.domain}", groups, tenant=self.directory)

    @property
    def owner(self) -> dict[str, str]:
        return auth(self.token("owner", ["grp-platform-owners"]))


SIDES = {
    "devleaps": Side("devleaps", ENTRA_TENANT, "example.com", "devleaps-1"),
    "acme": Side("acme", ACME_ENTRA_TENANT, "acme.example", "acme-1"),
}


def acme_config(tmp_path: Path) -> Path:
    """The fixture tree as tenant `acme`: same node keys, acme's own repos, and no opco-sr."""
    repo = tmp_path / "acme"
    shutil.copytree(CONFIG_FIXTURE, repo)
    tenant = repo / "tenant.yaml"
    tenant.write_text(
        tenant.read_text().replace("id: devleaps", "id: acme").replace("name: Devleaps", "name: Acme")
    )
    shutil.rmtree(repo / "nodes" / "opco-sr")
    for node in (repo / "nodes").rglob("node.yaml"):
        node.write_text(node.read_text().replace("github.com/Devleaps/", "github.com/acme/"))
    return repo


class FakeClickHouse:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        self.calls.append((sql.split("\n", 1)[0], params))
        return []


@pytest.fixture
def ch(app: FastAPI) -> FakeClickHouse:
    fake = FakeClickHouse()
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: fake)
    return fake


@pytest.fixture
def world(
    app: FastAPI, client: TestClient, settings: Settings, db: Session, tmp_path: Path
) -> dict[str, Any]:
    """Both tenants with a live config, signed-in owners and developers, a device, a kill list entry and audit
    entries each."""
    settings.token_secret = SECRET
    settings.telemetry_pseudonym_secret = SecretStr(s.PSEUDONYM_SECRET)
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    # acme claims its directory before its first config: publishing must keep that claim.
    db.add(Tenant(id="acme", name="acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, CONFIG_FIXTURE, sha=SIDES["devleaps"].sha)
    publish_config(db, acme_config(tmp_path), sha=SIDES["acme"].sha)

    devices: dict[str, uuid.UUID] = {}
    for side in SIDES.values():
        me = client.get("/v1/me", headers=side.owner)
        assert me.status_code == 200, me.text
        assert me.json()["tenant"] == side.tenant
        dev = client.get("/v1/me", headers=auth(side.token("dev", ["grp-platform"])))
        assert dev.json()["tenant"] == side.tenant
        device = Device(user_id=uuid.UUID(dev.json()["user_id"]), name=f"{side.tenant}-laptop")
        db.add(device)
        db.commit()
        devices[side.tenant] = device.id
        killed = client.post(
            "/v1/kill-list",
            json={"kind": "skill", "name": f"{side.tenant}-skill", "reason": "withdrawn"},
            headers=side.owner,
        )
        assert killed.status_code == 201, killed.text
    return {"devices": devices}


def other(tenant: str) -> str:
    return next(t for t in TENANTS if t != tenant)


@pytest.mark.parametrize("tenant", TENANTS)
def test_nodes_and_repos(client: TestClient, world: dict[str, Any], tenant: str) -> None:
    side = SIDES[tenant]
    body = client.get("/v1/nodes", headers=side.owner).json()
    assert body["scopes"] == [tenant]
    assert {n["path"].split(".")[0] for n in body["nodes"]} == {tenant}
    repos = {r for n in body["nodes"] for r in n["repos"]}
    assert repos and all(r.startswith(f"github.com/{tenant}/") for r in repos)  # remotes are lower-cased

    node = client.get("/v1/nodes/team-platform", headers=side.owner).json()
    assert node["path"] == f"{tenant}.opco-nl.dept-delivery.team-platform"
    assert client.get(f"/v1/nodes/{other(tenant)}", headers=side.owner).status_code == 404


def test_a_node_only_the_other_tenant_has_is_not_found(client: TestClient, world: dict[str, Any]) -> None:
    assert client.get("/v1/nodes/opco-sr", headers=SIDES["devleaps"].owner).status_code == 200
    assert client.get("/v1/nodes/opco-sr", headers=SIDES["acme"].owner).status_code == 404
    assert client.get("/v1/nodes/opco-sr/effective", headers=SIDES["acme"].owner).status_code == 404


@pytest.mark.parametrize("tenant", TENANTS)
def test_config_versions_and_rollback(
    client: TestClient, world: dict[str, Any], db: Session, tenant: str
) -> None:
    side, theirs = SIDES[tenant], SIDES[other(tenant)]
    versions = client.get("/v1/config/versions", headers=side.owner).json()["versions"]
    assert [v["sha"] for v in versions] == [side.sha]
    assert client.get(f"/v1/config/versions/{theirs.sha}", headers=side.owner).status_code == 404

    rollback = client.post("/v1/config/rollback", json={"sha": theirs.sha}, headers=side.owner)
    assert rollback.status_code == 404
    db.expire_all()
    their_tenant = db.get(Tenant, theirs.tenant)
    live = db.get(ConfigVersion, their_tenant.live_config_version_id) if their_tenant else None
    assert live is not None and live.git_sha == theirs.sha and live.status == "live"


@pytest.mark.parametrize("tenant", TENANTS)
def test_devices(client: TestClient, world: dict[str, Any], db: Session, tenant: str) -> None:
    side = SIDES[tenant]
    devices = client.get("/v1/devices", headers=side.owner).json()["devices"]
    assert [d["name"] for d in devices] == [f"{tenant}-laptop"]
    assert all(d["user"].endswith(f"@{side.domain}") for d in devices)

    theirs = world["devices"][other(tenant)]
    assert client.post(f"/v1/devices/{theirs}/revoke", headers=side.owner).status_code == 404
    db.expire_all()
    device = db.get(Device, theirs)
    assert device is not None and device.revoked_at is None


@pytest.mark.parametrize("tenant", TENANTS)
def test_audit_log(client: TestClient, world: dict[str, Any], db: Session, tenant: str) -> None:
    side, theirs = SIDES[tenant], SIDES[other(tenant)]
    entries = client.get("/v1/audit", params={"limit": 500}, headers=side.owner).json()["entries"]
    assert entries
    assert f"skill:{tenant}-skill" in {e["target"] for e in entries}
    assert f"skill:{theirs.tenant}-skill" not in {e["target"] for e in entries}
    assert not [e for e in entries if e["actor"].endswith(f"@{theirs.domain}")]
    # The other tenant's entries do exist; the API just never shows them.
    assert db.scalar(select(AuditLog).where(AuditLog.target == f"skill:{theirs.tenant}-skill")) is not None


@pytest.mark.parametrize("tenant", TENANTS)
def test_kill_list(client: TestClient, world: dict[str, Any], db: Session, tenant: str) -> None:
    side, theirs = SIDES[tenant], SIDES[other(tenant)]
    entries = client.get("/v1/kill-list", headers=side.owner).json()["entries"]
    assert [e["name"] for e in entries] == [f"{tenant}-skill"]

    their_skill = f"{theirs.tenant}-skill"
    assert client.delete(f"/v1/kill-list/skill/{their_skill}", headers=side.owner).status_code == 404
    # Killing the same name is this tenant's own entry; the other tenant's stays as it was.
    added = client.post(
        "/v1/kill-list", json={"kind": "skill", "name": their_skill, "reason": "mine"}, headers=side.owner
    )
    assert added.status_code == 201
    rows = db.scalars(select(KillListEntry).where(KillListEntry.asset_name == their_skill)).all()
    assert {(r.tenant_id, r.reason) for r in rows} == {(tenant, "mine"), (theirs.tenant, "withdrawn")}


@pytest.mark.parametrize("tenant", TENANTS)
@pytest.mark.parametrize("route", ["/v1/work/now", "/v1/work/delivered", "/v1/work/items"])
def test_work_board(
    client: TestClient, world: dict[str, Any], ch: FakeClickHouse, tenant: str, route: str
) -> None:
    side = SIDES[tenant]
    response = client.get(route, params={"node": "team-platform"}, headers=side.owner)
    assert response.status_code == 200, response.text
    assert response.json()["scopes"] == [f"{tenant}.opco-nl.dept-delivery.team-platform"]
    assert ch.calls
    for _, params in ch.calls:
        assert params["tenant"] == tenant
        assert other(tenant) not in params.get("paths", "")


def test_work_board_of_a_node_only_the_other_tenant_has(
    client: TestClient, world: dict[str, Any], ch: FakeClickHouse
) -> None:
    response = client.get("/v1/work/now", params={"node": "opco-sr"}, headers=SIDES["acme"].owner)
    assert response.status_code == 404
    assert ch.calls == []


# --- where the tenant comes from ---------------------------------------------------------------------------


def test_a_device_token_for_another_tenant_is_refused(
    client: TestClient, world: dict[str, Any], db: Session, settings: Settings
) -> None:
    device = db.get(Device, world["devices"]["devleaps"])
    assert device is not None
    good = issue_access_token(settings, user_id=device.user_id, device_id=device.id, tenant_id="devleaps")
    assert client.get("/v1/me", headers=auth(good)).json()["tenant"] == "devleaps"

    forged = issue_access_token(settings, user_id=device.user_id, device_id=device.id, tenant_id="acme")
    response = client.get("/v1/me", headers=auth(forged))
    assert response.status_code == 401
    # Inside acme (the token's tenant) row-level security hides devleaps' device (TEMPA-051).
    assert response.json()["detail"] == "unknown device"


def test_a_sign_in_from_an_unmapped_directory_is_refused(
    app: FastAPI, client: TestClient, world: dict[str, Any], db: Session
) -> None:
    stranger = "99999999-8888-7777-6666-555555555555"
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT, stranger
    )
    token = entra_token("eve@stranger.example", ["grp-platform-owners"], tenant=stranger)
    response = client.get("/v1/me", headers=auth(token))
    assert response.status_code == 403
    assert "not connected to a Tempa tenant" in response.json()["detail"]
    assert db.scalar(select(User).where(User.email == "eve@stranger.example")) is None


def test_the_same_person_in_two_directories_is_two_users(client: TestClient, world: dict[str, Any]) -> None:
    oid = str(uuid.uuid4())
    home = entra_token("sam@example.com", ["grp-platform"], oid=oid)
    acme = entra_token("sam@example.com", ["grp-platform"], oid=oid, tenant=ACME_ENTRA_TENANT)
    a = client.get("/v1/me", headers=auth(home)).json()
    b = client.get("/v1/me", headers=auth(acme)).json()
    assert (a["tenant"], b["tenant"]) == ("devleaps", "acme")
    assert a["user_id"] != b["user_id"]


def test_publishing_a_config_keeps_the_tenants_directory_claim(
    db: Session, settings: Settings, tmp_path: Path
) -> None:
    """A publish owns `tenants.settings` and replaces it whole; the platform's keys (`entra_tenant_ids`, the
    config source, ...) live in `platform_settings` and survive every publish (TEMPA-052)."""
    platform = {"entra_tenant_ids": [ACME_ENTRA_TENANT], "feature_flags": {"x": True}}
    db.add(Tenant(id="acme", name="acme", settings={"default_node": "stale"}, platform_settings=platform))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    publish_config(db, acme_config(tmp_path / "again"), sha="acme-2")

    db.expire_all()
    acme = db.get(Tenant, "acme")
    assert acme is not None
    assert acme.platform_settings == platform
    assert acme.settings["default_node"] == "team-platform"  # the config's keys are updated
    assert set(acme.settings) == {"profile_ttl_seconds", "retention_days", "default_node"}
    assert tenant_for_entra(db, settings, ACME_ENTRA_TENANT) == "acme"


def test_bootstrap_admins_only_own_the_home_tenant(
    client: TestClient, world: dict[str, Any], settings: Settings
) -> None:
    settings.bootstrap_admins = ["root@example.com"]
    home = entra_token("root@example.com", [])
    acme = entra_token("root@example.com", [], tenant=ACME_ENTRA_TENANT)
    assert client.get("/v1/me", headers=auth(home)).json()["roles"] == [
        {"node": "devleaps", "path": "devleaps", "role": "platform_owner"}
    ]
    assert client.get("/v1/me", headers=auth(acme)).json()["roles"] == []
