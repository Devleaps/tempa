"""Per-tenant settings in the database (TEMPA-052): ownership, precedence, the admin API and its MCP tools.

`devleaps` is the home tenant: every platform key it has not stored falls back to today's environment
variables. `acme` is a second tenant on the same installation: no environment fallback at all.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Tenant
from tempa_api.routes.config import Clients, get_clients
from tempa_api.services import tenant_settings as ts
from tempa_api.services.tenant_settings import (
    ConfigOwnedSettings,
    ConfigSourceSettings,
    PlatformSettings,
    SettingsPatch,
)
from tests import test_mcp_server as mcp
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, DirectoriesVerifier, auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_tenant_isolation import SIDES, acme_config

DEVLEAPS_OWNER = SIDES["devleaps"].owner
ACME_OWNER = SIDES["acme"].owner
NL_ADMIN = auth(entra_token("nl@example.com", ["grp-nl-admins"]))
LEAD = auth(entra_token("lead@example.com", ["grp-platform-leads"]))
ACME_SOURCE = {"kind": "github", "repo": "acme/tempa-config", "branch": "main"}


def env(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "tenant_id": "devleaps",
        "entra_tenant_id": ENTRA_TENANT,
        "config_repo": "Devleaps/tempa-config-example",
        "config_overlay_repo": "Devleaps/tempa-config-example-demo",
        "config_sync_interval_seconds": 120,
        "mcp_urls": {"company-docs": "https://docs.dev.example.org/mcp"},
        "bootstrap_admins": ["Root@Example.com"],
    }
    return Settings(**(base | overrides))


# --- precedence (pure) -------------------------------------------------------------------------------------


def test_the_home_tenant_falls_back_to_the_environment_for_every_unset_key() -> None:
    eff = ts.resolve("devleaps", PlatformSettings(), ConfigOwnedSettings(), env())
    assert eff.home
    assert eff.config_source == ConfigSourceSettings(
        repo="Devleaps/tempa-config-example",
        overlay_repo="Devleaps/tempa-config-example-demo",
        sync_interval_seconds=120,
    )
    assert eff.mcp_urls == {"company-docs": "https://docs.dev.example.org/mcp"}
    assert eff.bootstrap_admins == {"root@example.com"}
    assert eff.entra_tenant_ids == (ENTRA_TENANT,)
    assert eff.feature_flags == {}
    assert eff.sources == {
        "config_source": "environment",
        "git_known_hosts": "default",
        "config_mode": "default",
        "entra_tenant_ids": "environment",
        "mcp_urls": "environment",
        "bootstrap_admins": "environment",
        "feature_flags": "default",
        "limits": "default",
        "login_policy": "default",
        "min_cli_version": "default",
        "publish_approvals": "default",
        "config_pull_requests": "default",
        "telemetry_retention": "default",
        "strict_repos": "default",
        "decision_trail_retention_days": "default",
        "decision_trail_unlinked_retention_days": "default",
    }


def test_a_stored_value_beats_the_environment_key_by_key() -> None:
    stored = PlatformSettings(
        mcp_urls={"company-docs": "https://docs.example.org/mcp"},
        bootstrap_admins=[],
        feature_flags={"x": True},
    )
    eff = ts.resolve("devleaps", stored, ConfigOwnedSettings(), env())
    assert eff.mcp_urls == {"company-docs": "https://docs.example.org/mcp"}
    assert eff.bootstrap_admins == frozenset()  # an empty list is a value: nobody, not the environment's
    assert eff.flag("x") and not eff.flag("y")
    assert isinstance(eff.config_source, ConfigSourceSettings)
    assert eff.config_source.repo == "Devleaps/tempa-config-example"
    assert (eff.sources["mcp_urls"], eff.sources["bootstrap_admins"], eff.sources["config_source"]) == (
        "tenant",
        "tenant",
        "environment",
    )


def test_another_tenant_never_sees_the_environment() -> None:
    eff = ts.resolve("acme", PlatformSettings(), ConfigOwnedSettings(), env())
    assert not eff.home
    assert eff.config_source is None
    assert (eff.mcp_urls, eff.bootstrap_admins, eff.entra_tenant_ids) == ({}, frozenset(), ())
    assert set(eff.sources.values()) == {"default"}


def test_the_installations_own_directory_always_stays_with_the_home_tenant() -> None:
    stored = PlatformSettings(entra_tenant_ids=[ACME_ENTRA_TENANT.upper()])
    eff = ts.resolve("devleaps", stored, ConfigOwnedSettings(), env())
    assert eff.entra_tenant_ids == (ENTRA_TENANT, ACME_ENTRA_TENANT)
    acme = ts.resolve("acme", stored, ConfigOwnedSettings(), env())
    assert acme.entra_tenant_ids == (ACME_ENTRA_TENANT,)


def test_a_stored_value_that_no_longer_validates_counts_as_unset() -> None:
    stored = ts.stored_platform({"mcp_urls": {"x": "ftp://nope"}, "feature_flags": {"ok": True}, "junk": 1})
    assert stored.mcp_urls is None and stored.feature_flags == {"ok": True}


# --- the patch (pure) --------------------------------------------------------------------------------------


def test_patch_is_tri_state() -> None:
    stored = {"feature_flags": {"a": True}, "bootstrap_admins": ["x@acme.example"], "entra_tenant_ids": ["d"]}
    patch = SettingsPatch.model_validate(
        {"bootstrap_admins": None, "mcp_urls": {"company-docs": "https://brain.acme.example/mcp"}}
    )
    new, change = ts.apply_patch(stored, patch)
    assert new == {
        "feature_flags": {"a": True},  # absent: left alone
        "mcp_urls": {"company-docs": "https://brain.acme.example/mcp"},  # value: set
        "entra_tenant_ids": ["d"],  # operator key: never touched
    }
    assert (change.set, change.cleared) == (("mcp_urls",), ("bootstrap_admins",))
    again, nothing = ts.apply_patch(new, patch)
    assert again == new and not nothing


@pytest.mark.parametrize(
    "body",
    [
        {"config_source": {"repo": "not a repo"}},
        {"config_source": {"repo": "acme/cfg", "branch": "../main"}},
        {"config_source": {"repo": "acme/cfg", "overlay_repo": "ACME/cfg"}},
        {"config_source": {"repo": "acme/cfg", "kind": "gitlab"}},
        {"config_source": {"repo": "acme/cfg", "sync_interval_seconds": -1}},
        {"mcp_urls": {"company-docs": "http://brain.acme.example/mcp"}},
        {"mcp_urls": {"Second Brain": "https://brain.acme.example/mcp"}},
        {"bootstrap_admins": ["not-an-address"]},
        {"feature_flags": {"x": "yes"}},
        {"entra_tenant_ids": [ACME_ENTRA_TENANT]},
        {"github_token": "ghp_x"},
    ],
)
def test_patch_validation(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate(body)


# --- the API -----------------------------------------------------------------------------------------------


@pytest.fixture
def two_tenants(app: FastAPI, settings: Settings, db: Session, tmp_path: Path) -> Settings:
    """devleaps (home, env-configured) and acme (its own directory) with a live config each."""
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    db.add(Tenant(id="acme", name="acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, CONFIG_FIXTURE, sha="devleaps-1")
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    settings.mcp_urls = {"company-docs": "https://docs.dev.example.org/mcp"}
    settings.github_token = "ghp_installation-token-never-shown"
    settings.github_webhook_secret = "webhook-secret-never-shown"
    settings.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer never-shown")}}
    return settings


def test_get_shows_the_effective_settings_and_where_they_come_from(
    client: TestClient, two_tenants: Settings
) -> None:
    response = client.get("/v1/tenant/settings", headers=DEVLEAPS_OWNER)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["tenant"], body["home"]) == ("devleaps", True)
    # The plan (TEMPA-071) is the cloud module's: Community reports none (its own test: test_community.py).
    assert body["plan"] is None or (body["plan"]["tenant"], body["plan"]["plan"]["id"]) == (
        "devleaps",
        "free",
    )
    assert body["platform"]["config_source"]["repo"] == "Devleaps/tempa-config-example"
    assert body["platform"]["mcp_urls"] == {"company-docs": "https://docs.dev.example.org/mcp"}
    assert body["sources"]["config_source"] == "environment"
    assert body["config"]["default_node"] == "team-platform"
    assert "entra_tenant_ids" not in body["editable"]
    assert "never-shown" not in response.text


def test_another_tenant_gets_its_own_settings_without_the_environment(
    client: TestClient, two_tenants: Settings
) -> None:
    body = client.get("/v1/tenant/settings", headers=ACME_OWNER).json()
    assert (body["tenant"], body["home"]) == ("acme", False)
    assert body["platform"]["config_source"] is None
    assert body["platform"]["mcp_urls"] == {}
    assert body["platform"]["entra_tenant_ids"] == [ACME_ENTRA_TENANT]
    assert body["sources"]["entra_tenant_ids"] == "tenant"


@pytest.mark.parametrize("who", [NL_ADMIN, LEAD])
def test_only_platform_owners_of_the_tenant(client: TestClient, two_tenants: Settings, who: Any) -> None:
    assert client.get("/v1/tenant/settings", headers=who).status_code == 403
    patch = client.patch("/v1/tenant/settings", json={"feature_flags": {"x": True}}, headers=who)
    assert patch.status_code == 403


def test_patch_sets_clears_and_is_audited_without_values(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    changes = {
        "feature_flags": {"beta": True},
        "mcp_urls": {"company-docs": "https://brain.acme.example/mcp"},
    }
    response = client.patch("/v1/tenant/settings", json=changes, headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["platform"]["feature_flags"] == {"beta": True}
    assert body["sources"]["mcp_urls"] == "tenant"

    cleared = client.patch("/v1/tenant/settings", json={"mcp_urls": None}, headers=ACME_OWNER).json()
    assert cleared["platform"]["mcp_urls"] == {} and cleared["sources"]["mcp_urls"] == "default"
    # Nothing changes: no audit entry.
    assert client.patch("/v1/tenant/settings", json={"mcp_urls": None}, headers=ACME_OWNER).status_code == 200

    rows = db.scalars(
        select(AuditLog).where(AuditLog.action == "tenant.settings_change").order_by(AuditLog.id)
    )
    entries = [(r.tenant_id, r.actor, r.target, r.details) for r in rows]
    assert entries == [
        (
            "acme",
            "owner@acme.example",
            "acme",
            {"set": ["feature_flags", "mcp_urls"], "cleared": [], "mcp_urls": ["company-docs"]},
        ),
        ("acme", "owner@acme.example", "acme", {"set": [], "cleared": ["mcp_urls"]}),
    ]
    assert "brain.acme.example" not in json.dumps([e[3] for e in entries])
    assert audit.verify(db).ok


PUBLISHING = {
    "publish_approvals": {"required": 1, "by_kind": {"tenant": 2}},
    "config_pull_requests": {"enabled": True, "branch_prefix": "tempa/"},
}


def test_publishing_settings_are_changed_and_audited_with_what_they_are_now(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    """TEMPA-272: the approvals and pull requests a platform owner sets are in the audit entry."""
    response = client.patch("/v1/tenant/settings", json=PUBLISHING, headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["platform"]["publish_approvals"] == PUBLISHING["publish_approvals"]
    assert body["platform"]["config_pull_requests"] == PUBLISHING["config_pull_requests"]
    assert body["sources"]["publish_approvals"] == "tenant"
    assert {"publish_approvals", "config_pull_requests", "mcp_urls"} <= set(body["editable"])

    cleared = client.patch("/v1/tenant/settings", json={"publish_approvals": None}, headers=ACME_OWNER).json()
    assert cleared["platform"]["publish_approvals"] is None
    assert cleared["sources"]["publish_approvals"] == "default"

    rows = db.scalars(
        select(AuditLog).where(AuditLog.action == "tenant.settings_change").order_by(AuditLog.id)
    )
    assert [r.details for r in rows] == [
        {"set": ["config_pull_requests", "publish_approvals"], "cleared": []} | PUBLISHING,
        {"set": [], "cleared": ["publish_approvals"]},
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"publish_approvals": {"required": 6}}, "less than or equal to 5"),
        ({"publish_approvals": {"required": 1, "by_kind": {"region": 1}}}, "tenant"),
        ({"config_pull_requests": {"enabled": True, "branch_prefix": "tempa"}}, "branch prefix like tempa/"),
        ({"mcp_urls": {"company-docs": "http://brain.acme.example/mcp"}}, "https"),
    ],
)
def test_a_bad_publishing_value_is_refused_with_why(
    client: TestClient, two_tenants: Settings, db: Session, change: dict[str, Any], message: str
) -> None:
    response = client.patch("/v1/tenant/settings", json=change, headers=ACME_OWNER)
    assert response.status_code == 422 and message in response.text
    assert db.scalar(select(AuditLog).where(AuditLog.action == "tenant.settings_change")) is None


@pytest.mark.parametrize("who", [NL_ADMIN, LEAD])
def test_only_platform_owners_of_the_whole_tenant_change_publishing(
    client: TestClient, two_tenants: Settings, db: Session, who: Any
) -> None:
    """A platform owner of part of the tree (nl) and a lead are refused, and nothing changes."""
    assert client.patch("/v1/tenant/settings", json=PUBLISHING, headers=who).status_code == 403
    db.expire_all()
    devleaps = db.get(Tenant, "devleaps")
    assert devleaps is not None and "publish_approvals" not in (devleaps.platform_settings or {})


def test_a_patch_never_reaches_another_tenant(client: TestClient, two_tenants: Settings, db: Session) -> None:
    client.patch("/v1/tenant/settings", json={"feature_flags": {"beta": True}}, headers=ACME_OWNER)
    devleaps = client.get("/v1/tenant/settings", headers=DEVLEAPS_OWNER).json()
    assert devleaps["platform"]["feature_flags"] == {}
    db.expire_all()
    stored = {t.id: t.platform_settings for t in db.scalars(select(Tenant))}
    assert stored["devleaps"] == {}
    assert stored["acme"]["feature_flags"] == {"beta": True}


def test_the_home_tenant_overrides_and_clears_back_to_the_environment(
    client: TestClient, two_tenants: Settings
) -> None:
    prd = {"company-docs": "https://docs.example.org/mcp"}
    body = client.patch("/v1/tenant/settings", json={"mcp_urls": prd}, headers=DEVLEAPS_OWNER).json()
    assert (body["platform"]["mcp_urls"], body["sources"]["mcp_urls"]) == (prd, "tenant")
    body = client.patch("/v1/tenant/settings", json={"mcp_urls": None}, headers=DEVLEAPS_OWNER).json()
    assert body["platform"]["mcp_urls"] == {"company-docs": "https://docs.dev.example.org/mcp"}
    assert body["sources"]["mcp_urls"] == "environment"


def test_the_home_tenant_sets_its_config_source(
    client: TestClient, two_tenants: Settings, github: "ReadableGitHub"
) -> None:
    source = {"kind": "github", "repo": "Devleaps/tempa-config-2", "branch": "main"}
    response = client.patch("/v1/tenant/settings", json={"config_source": source}, headers=DEVLEAPS_OWNER)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["platform"]["config_source"] == source | {
        "overlay_repo": None,
        "overlay_branch": "main",
        "sync_interval_seconds": 300,
        "credentials": None,
        "check_fork_pull_requests": False,
    }
    assert body["sources"]["config_source"] == "tenant"


NEEDS_CREDENTIALS = ts.NEEDS_OWN_CREDENTIALS


def test_another_tenant_cannot_set_a_config_source_with_the_shared_token(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    """The installation's GitHub token is the home tenant's only: another tenant's github source needs a
    git_token of its own (TEMPA-079; tests/test_git_source.py has the tenant that stores one)."""
    response = client.patch("/v1/tenant/settings", json={"config_source": ACME_SOURCE}, headers=ACME_OWNER)
    assert response.status_code == 422
    assert response.json()["detail"] == NEEDS_CREDENTIALS
    owner = ACME_OWNER["Authorization"].removeprefix("Bearer ")
    ok, text = mcp.call(client, owner, "update_tenant_settings", changes={"config_source": ACME_SOURCE})
    assert not ok and "422" in text and NEEDS_CREDENTIALS in text
    # Clearing is fine (nothing to sync), and nothing was stored or audited.
    cleared = client.patch("/v1/tenant/settings", json={"config_source": None}, headers=ACME_OWNER)
    assert cleared.status_code == 200 and cleared.json()["platform"]["config_source"] is None
    db.expire_all()
    acme = db.get(Tenant, "acme")
    assert acme is not None and "config_source" not in acme.platform_settings
    assert db.scalar(select(AuditLog).where(AuditLog.action == "tenant.settings_change")) is None


@pytest.fixture
def own_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stands in for TEMPA-053/079: every tenant has Git credentials of its own."""
    monkeypatch.setattr(ts, "may_use_installation_token", lambda tenant_id, settings: True)


class ReadableGitHub:
    """GitHub as the tenants' credentials see it: `readable` repos answer a head, others are refused."""

    def __init__(self) -> None:
        self.readable: set[str] = set()
        self.asked: list[str] = []

    def client(self, token: str) -> "ReadableGitHub":
        return self

    def head(self, repo: str, branch: str) -> str:
        self.asked.append(f"{repo}@{branch}")
        if repo.lower() not in self.readable:
            raise httpx.HTTPStatusError(
                "404 Not Found",
                request=httpx.Request("GET", f"https://api.github.com/repos/{repo}"),
                response=httpx.Response(404),
            )
        return "a" * 40

    def fetch(self, repo: str, sha: str, dest: Path) -> None:
        raise AssertionError("setting a source reads the head only")

    def set_status(self, repo: str, sha: str, state: Any, description: str, target_url: str) -> None:
        raise AssertionError("setting a source posts no status")


@pytest.fixture
def github(app: FastAPI) -> ReadableGitHub:
    """Every repo the tests name is readable unless a test says otherwise (TEMPA-235's proof of access)."""
    fake = ReadableGitHub()
    fake.readable |= {
        "devleaps/tempa-config-2",
        "acme/cfg",
        "acme/taken",
        "devleaps/tempa-config-example",
    }
    app.dependency_overrides[get_clients] = lambda: Clients(github=fake.client)
    return fake


def test_a_github_source_is_set_only_once_tempa_can_read_it(
    client: TestClient, two_tenants: Settings, db: Session, own_credentials: None, github: ReadableGitHub
) -> None:
    """TEMPA-235: naming someone else's repo used to claim it, so its real owner got 409 later."""
    victim = {"kind": "github", "repo": "victim/private-config"}
    squat = client.patch("/v1/tenant/settings", json={"config_source": victim}, headers=ACME_OWNER)
    assert squat.status_code == 422
    assert "could not read victim/private-config@main" in squat.json()["detail"]
    db.expire_all()
    acme = db.get(Tenant, "acme")
    assert acme is not None and "config_source" not in (acme.platform_settings or {})
    # The repo's real owner sets it.
    github.readable.add("victim/private-config")
    assert (
        client.patch(
            "/v1/tenant/settings", json={"config_source": victim}, headers=DEVLEAPS_OWNER
        ).status_code
        == 200
    )
    # An overlay must be readable too; the same source again is not checked again.
    with_overlay = victim | {"overlay_repo": "victim/overlay"}
    refused = client.patch(
        "/v1/tenant/settings", json={"config_source": with_overlay}, headers=DEVLEAPS_OWNER
    )
    assert refused.status_code == 422 and "victim/overlay@main" in refused.json()["detail"]
    asked = len(github.asked)
    assert (
        client.patch(
            "/v1/tenant/settings", json={"config_source": victim}, headers=DEVLEAPS_OWNER
        ).status_code
        == 200
    )
    assert len(github.asked) == asked


@pytest.mark.parametrize(
    "repo", ["Devleaps/tempa-config-example", "devleaps/TEMPA-CONFIG-EXAMPLE", "acme/taken"]
)
def test_a_repo_belongs_to_one_tenants_config_source(
    client: TestClient,
    two_tenants: Settings,
    db: Session,
    repo: str,
    own_credentials: None,
    github: ReadableGitHub,
) -> None:
    other = db.get(Tenant, "devleaps")
    assert other is not None
    other.platform_settings = {
        "config_source": {
            "kind": "github",
            "repo": "Devleaps/tempa-config-example",
            "overlay_repo": "acme/taken",
        }
    }
    db.commit()
    response = client.patch(
        "/v1/tenant/settings",
        json={"config_source": {"repo": "acme/cfg", "overlay_repo": repo}},
        headers=ACME_OWNER,
    )
    assert response.status_code == 409
    assert "already the config source of another tenant" in response.json()["detail"]


def test_operator_keys_are_refused(client: TestClient, two_tenants: Settings) -> None:
    response = client.patch(
        "/v1/tenant/settings", json={"entra_tenant_ids": [ENTRA_TENANT]}, headers=ACME_OWNER
    )
    assert response.status_code == 422
    assert "operator" in response.text


# --- settings that apply: bootstrap admins and MCP urls ----------------------------------------------------


def roles(client: TestClient, token: str) -> list[dict[str, str]]:
    response = client.get("/v1/me", headers=auth(token))
    assert response.status_code == 200, response.text
    result: list[dict[str, str]] = response.json()["roles"]
    return result


def test_bootstrap_admins_come_from_the_tenants_settings(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    two_tenants.bootstrap_admins = ["root@example.com"]
    acme_root = entra_token("root@acme.example", [], tenant=ACME_ENTRA_TENANT)
    home_root = entra_token("root@example.com", [])
    assert roles(client, acme_root) == []
    assert roles(client, home_root) == [{"node": "devleaps", "path": "devleaps", "role": "platform_owner"}]

    for tenant, admins in (("acme", ["Root@Acme.example"]), ("devleaps", [])):
        row = db.get(Tenant, tenant)
        assert row is not None
        row.platform_settings = row.platform_settings | {"bootstrap_admins": admins}
    db.commit()
    assert roles(client, acme_root) == [{"node": "acme", "path": "acme", "role": "platform_owner"}]
    assert roles(client, home_root) == []  # the stored (empty) list beats TEMPA_BOOTSTRAP_ADMINS


def test_mcp_urls_come_from_the_tenants_settings(client: TestClient, two_tenants: Settings) -> None:
    def brain(headers: dict[str, str]) -> str:
        body = client.get("/v1/nodes/team-platform/effective", headers=headers).json()
        return next(m["url"] for m in body["profile"]["mcp"] if m["name"] == "company-docs")

    assert brain(DEVLEAPS_OWNER) == "https://docs.dev.example.org/mcp"  # the environment, home tenant
    assert brain(ACME_OWNER) == "https://mcp.orq.ai/v1/devleaps/company-docs"  # the config repo's
    client.patch(
        "/v1/tenant/settings",
        json={"mcp_urls": {"company-docs": "https://brain.acme.example/mcp"}},
        headers=ACME_OWNER,
    )
    assert brain(ACME_OWNER) == "https://brain.acme.example/mcp"
    assert brain(DEVLEAPS_OWNER) == "https://docs.dev.example.org/mcp"


# --- MCP tools ---------------------------------------------------------------------------------------------


def test_mcp_tools_read_and_change_the_settings(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    owner = DEVLEAPS_OWNER["Authorization"].removeprefix("Bearer ")
    ok, body = mcp.call(client, owner, "get_tenant_settings")
    assert ok and body["tenant"] == "devleaps"
    ok, body = mcp.call(client, owner, "update_tenant_settings", changes={"feature_flags": {"beta": True}})
    assert ok and body["platform"]["feature_flags"] == {"beta": True}
    row = db.scalar(select(AuditLog).where(AuditLog.action == "tenant.settings_change"))
    assert row is not None and row.channel == "mcp"

    lead = LEAD["Authorization"].removeprefix("Bearer ")
    ok, text = mcp.call(client, lead, "update_tenant_settings", changes={"feature_flags": {}})
    assert not ok and "403" in text


# --- strict mode for unregistered repos (TEMPA-290) --------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "partner_id", "strict"),
    [("partner", None, True), ("standard", "devleaps", True), ("standard", None, False)],
)
def test_strict_repos_is_on_by_default_for_partners_and_their_clients(
    kind: str, partner_id: str | None, strict: bool
) -> None:
    assert ts.strict_repos_default(kind, partner_id) is strict


def resolved_strict(client: TestClient, who: dict[str, str]) -> Any:
    response = client.get("/v1/repos/resolve", params={"remote": "github.com/acme/app"}, headers=who)
    assert response.status_code == 200, response.text
    return response.json()["strict_repos"]


def test_a_platform_owner_sets_strict_repos_and_repo_resolve_answers_it(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    body = client.get("/v1/tenant/settings", headers=ACME_OWNER).json()
    assert (body["strict_repos"], body["platform"]["strict_repos"]) == (False, None)
    assert resolved_strict(client, ACME_OWNER) is False

    response = client.patch("/v1/tenant/settings", json={"strict_repos": True}, headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    assert response.json()["strict_repos"] is True
    assert response.json()["sources"]["strict_repos"] == "tenant"
    assert resolved_strict(client, ACME_OWNER) is True
    assert resolved_strict(client, DEVLEAPS_OWNER) is False  # another tenant's setting is its own

    # Cleared: the default again, which is on once acme is a partner's client.
    client.patch("/v1/tenant/settings", json={"strict_repos": None}, headers=ACME_OWNER)
    assert resolved_strict(client, ACME_OWNER) is False
    db.execute(update(Tenant).where(Tenant.id == "acme").values(partner_id="devleaps"))
    db.commit()
    assert resolved_strict(client, ACME_OWNER) is True
    client.patch("/v1/tenant/settings", json={"strict_repos": False}, headers=ACME_OWNER)
    assert resolved_strict(client, ACME_OWNER) is False


def test_only_a_platform_owner_changes_strict_repos(client: TestClient, two_tenants: Settings) -> None:
    for who in (NL_ADMIN, LEAD):
        refused = client.patch("/v1/tenant/settings", json={"strict_repos": False}, headers=who)
        assert refused.status_code == 403
    assert resolved_strict(client, LEAD) is False  # anyone in the tenant may read it, for their CLI
    bad = client.patch("/v1/tenant/settings", json={"strict_repos": "yes"}, headers=DEVLEAPS_OWNER)
    assert bad.status_code == 422
