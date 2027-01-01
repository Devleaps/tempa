"""Every MCP write tool is audited with channel `mcp` (TEMPA-098).

One scenario per write tool: the arrangement goes through the REST API (channel `api`) or straight into the
database, then the tool runs once through `/mcp`, and a new audit entry with the tool's action and channel
`mcp` must exist. `test_every_write_tool_has_a_scenario` fails when a write tool is added without one.
"""

import base64
import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from tempa_api.auth import mcp_oauth as oauth
from tempa_api.auth.tokens import hash_secret
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Device, McpClient, McpGrant, McpRefreshToken, Tenant
from tempa_api.routes.config import Clients, get_clients
from tempa_api.routes.domains import txt_lookup
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.routes.operator import get_telemetry_writer
from tempa_api.services import config_store, git_url, github_app, lifecycle
from tempa_api.services.accounts import sign_in
from tempa_api.services.sync_status import TRACKER
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tests.auth_helpers import ACME_ENTRA_TENANT, auth, entra_token
from tests.test_config_upload import tgz_of
from tests.test_domains import DOMAIN, FakeDns
from tests.test_git_source import Remote, git_source, set_source
from tests.test_github_app import CODE, FakeApp
from tests.test_github_app import KEY as APP_KEY
from tests.test_library import seed
from tests.test_lifecycle import FakeWriter
from tests.test_lifecycle import world as world  # noqa: F401 (devleaps and acme, the operator configured)
from tests.test_mcp_server import ACTION_TOOLS, WRITE_TOOLS, call
from tests.test_mcp_user_sign_in import seed_sign_in
from tests.test_memberships import login, signed_in
from tests.test_pack_validator import PACK_FIXTURE
from tests.test_subscriptions import VALUES, WEB_PACK, web_version
from tests.test_tenant_isolation import acme_config

OPS = entra_token("ops@example.com", [])
HOME = entra_token("owner@example.com", ["grp-platform-owners"])
ACME = entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)
PA = entra_token("pa@example.com", [])
CON = entra_token("con@example.com", [])
DIRECTORY = "c1c1c1c1-0000-4000-8000-000000000001"
STANDARD = "standards/audited.md"


@dataclass
class Env:
    """The test's app, database and helpers to arrange a scenario through the REST API."""

    client: TestClient
    db: Session
    app: FastAPI
    settings: Settings
    tmp_path: Path
    owner_engine: Engine
    monkeypatch: pytest.MonkeyPatch

    def rest(self, method: str, path: str, token: str, **kwargs: Any) -> Any:
        response = self.client.request(method, path, headers=auth(token), **kwargs)
        assert response.status_code < 300, f"{method} {path}: {response.status_code} {response.text}"
        return response.json() if response.content else None

    def draft(self) -> str:
        return str(self.rest("POST", "/v1/config/drafts", ACME, json={"title": "Audit"})["id"])

    def put(self, draft: str) -> None:
        body = {"path": STANDARD, "content": "---\ndescription: Audited\n---\n\n# Audited\n"}
        self.rest("PUT", f"/v1/config/drafts/{draft}/file", ACME, json=body)

    def publish_a_draft(self) -> None:
        draft = self.draft()
        self.put(draft)
        self.rest("POST", f"/v1/config/drafts/{draft}/publish", ACME, json={})

    def dns(self) -> FakeDns:
        fake = FakeDns()
        self.app.dependency_overrides[txt_lookup] = lambda: fake
        return fake

    def domain(self, *, verified: bool = False) -> None:
        """acme claims DOMAIN and publishes its TXT record in the fake DNS (and verifies it)."""
        fake = self.dns()
        added = self.rest("POST", "/v1/tenant/domains", ACME, json={"domain": DOMAIN})
        record = added["domain"]["record"]
        fake.records[record["name"]] = [record["value"]]
        if verified:
            self.rest("POST", f"/v1/tenant/domains/{DOMAIN}/verify", ACME)

    def join_request(self) -> str:
        self.domain(verified=True)
        body = {"join_policy": "approval", "default_node": "team-data"}
        self.rest("PATCH", f"/v1/tenant/domains/{DOMAIN}", ACME, json=body)
        signed_in(self.owner_engine, login(f"ann@{DOMAIN}", verified=True), tenant="acme")
        return str(self.rest("GET", "/v1/join-requests", ACME)["join_requests"][0]["id"])

    def secrets_on(self) -> None:
        self.settings.secrets_kek = SecretStr(base64.b64encode(os.urandom(32)).decode())

    def subscription(self) -> str:
        seed(self.db, WEB_PACK)
        body = {"pack": "web-basics", "node": "team-platform", "mcp_values": VALUES}
        made = self.rest("POST", "/v1/library/subscriptions", ACME, json=body)
        self.rest("POST", f"/v1/config/drafts/{made['draft']['id']}/publish", ACME, json={})
        return str(made["subscription"]["id"])

    def suspend_acme(self) -> None:
        self.rest("POST", "/v1/operator/tenants/acme/suspend", OPS, json={})

    def mcp_connection(self) -> tuple[str, str]:
        """Ann (Google, acme) with an OAuth connection, the grant written as the consent page would
        (tests/test_mcp_oauth.py goes through the sign-in): her MCP access token and the grant's id."""
        user = signed_in_user(self.owner_engine, "acme")
        assert user.account_id is not None
        now = datetime.now(UTC)
        scope = " ".join(oauth.SCOPES)
        client = McpClient(
            id="tmc_audit", name="Claude", redirect_uris=["https://claude.ai/cb"], scope=scope, created_at=now
        )
        grant = McpGrant(
            tenant_id="acme",
            user_id=user.id,
            account_id=user.account_id,
            client_id=client.id,
            provider="google",
            scope=scope,
            resource=oauth.resource(self.settings),
            status="active",
            code_challenge="x" * 43,
            redirect_uri="https://claude.ai/cb",
            code_expires_at=now,
            expires_at=now + timedelta(days=1),
            consented_tenants=["acme", "devleaps"],  # devleaps ticked on the consent page (#579)
        )
        self.db.add_all([client, grant])
        self.db.flush()
        refresh = McpRefreshToken(
            tenant_id="acme", grant_id=grant.id, token_hash=hash_secret("r"), expires_at=grant.expires_at
        )
        self.db.add(refresh)
        self.db.commit()
        token, _ = oauth.issue_access_token(
            self.settings,
            user_id=user.id,
            tenant_id="acme",
            account_id=user.account_id,
            client_id=client.id,
            grant_id=grant.id,
            scope=scope,
        )
        return token, str(grant.id)


ANN = login(f"ann@{DOMAIN}", verified=True)


def signed_in_user(owner_engine: Engine, tenant: str) -> Any:
    """Ann signs in to `tenant` (Google); her user there."""
    with Session(owner_engine, expire_on_commit=False) as session:
        user = sign_in(session, ANN, tenant).user
        session.commit()
    return user


Call = tuple[str, dict[str, Any]]
Scenario = Callable[[Env], Call]
SCENARIOS: dict[str, tuple[str, Scenario]] = {}
"""Per write tool: the audit action it must record, and how to arrange a successful call (token and
arguments)."""


def scenario(tool: str, action: str) -> Callable[[Scenario], Scenario]:
    def register(arrange: Scenario) -> Scenario:
        SCENARIOS[tool] = (action, arrange)
        return arrange

    return register


def plain(tool: str, action: str, token: str, arguments: dict[str, Any]) -> None:
    """A tool that needs nothing beyond the two tenants."""
    SCENARIOS[tool] = (action, lambda env: (token, arguments))


def on_a_draft(tool: str, arguments: dict[str, Any], *, with_file: bool = False) -> None:
    """A draft edit (TEMPA-084 to 087), audited `config.draft_edit` since TEMPA-098, on a new acme draft."""

    def arrange(env: Env) -> Call:
        draft = env.draft()
        if with_file:
            env.put(draft)
        return ACME, {"draft_id": draft} | arguments

    SCENARIOS[tool] = ("config.draft_edit", arrange)


# --- config drafts, the editors and upload (TEMPA-082, 084 to 087) -----------------------------------------

plain("create_draft", "config.draft_create", ACME, {"title": "By an agent"})
on_a_draft("put_draft_file", {"path": "standards/agent.md", "content": "# Agent\n"})
on_a_draft("delete_draft_file", {"path": STANDARD}, with_file=True)
on_a_draft("rename_draft_file", {"path": STANDARD, "to": "standards/renamed.md"}, with_file=True)
on_a_draft("draft_add_node", {"id": "team-web", "kind": "team", "parent": "opco-nl"})
on_a_draft("draft_update_node", {"node": "team-data", "name": "Data"})
on_a_draft("draft_move_node", {"node": "team-data", "parent": "dept-delivery"})
on_a_draft("draft_delete_node", {"node": "team-data", "force": True})
on_a_draft("draft_set_setting", {"node": "team-data", "key": "sync_interval", "value": "1h"})
on_a_draft(
    "draft_put_asset",
    {"kind": "mcp", "name": "atlas", "create": True, "endpoint": {"url": "https://atlas.example.com/mcp"}},
)
on_a_draft("draft_rename_asset", {"kind": "mcp", "name": "company-docs", "to": "brain"})
on_a_draft("draft_delete_asset", {"kind": "mcp", "name": "company-docs", "force": True})
on_a_draft("draft_put_policy_file", {"bundle": "make_hints", "file": "make.rego", "create": True})
on_a_draft("draft_rename_policy_bundle", {"name": "python_uv", "to": "uv"})
on_a_draft("draft_delete_policy_bundle", {"name": "python_uv", "force": True})


@scenario("rebase_draft", "config.draft_edit")
def _rebase(env: Env) -> Call:
    behind = env.draft()
    env.publish_a_draft()
    return ACME, {"draft_id": behind}


@scenario("publish_draft", "config.publish")
def _publish(env: Env) -> Call:
    draft = env.draft()
    env.put(draft)
    return ACME, {"draft_id": draft}


@scenario("discard_draft", "config.draft_discard")
def _discard(env: Env) -> Call:
    return ACME, {"draft_id": env.draft()}


@scenario("upload_config", "config.upload")
def _upload(env: Env) -> Call:
    root = acme_config(env.tmp_path / "package")
    files = {f.path: f.data for f in config_store.bundle_from_dir(root).files}
    return ACME, {"archive_base64": base64.b64encode(tgz_of(files)).decode()}


def stage_on_team_data(env: Env) -> None:
    """An acme draft staged on team-data (TEMPA-091)."""
    draft = env.draft()
    env.put(draft)
    body = {"canary": ["team-data"]}
    env.rest("POST", f"/v1/config/drafts/{draft}/publish", ACME, json=body)


@scenario("promote_rollout", "config.publish")
def _promote(env: Env) -> Call:
    stage_on_team_data(env)
    return ACME, {}


@scenario("abort_rollout", "config.rollout_abort")
def _abort(env: Env) -> Call:
    stage_on_team_data(env)
    return ACME, {"reason": "by an agent"}


plain(
    "engage_kill_switch",
    "kill_switch.engage",
    ACME,
    {"mode": "minimal", "reason": "agent", "node": "team-data"},
)


@scenario("release_kill_switch", "kill_switch.release")
def _release(env: Env) -> Call:
    body = {"mode": "minimal", "reason": "x", "node": "team-data"}
    env.rest("POST", "/v1/config/kill-switches", ACME, json=body)
    return ACME, {"node": "team-data"}


ACME_OTHER = entra_token("other@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)


@scenario("approve_draft", "config.approve")
def _approve_draft(env: Env) -> Call:
    """A draft by one acme owner, approved by another (TEMPA-088)."""
    draft = env.draft()
    env.put(draft)
    return ACME_OTHER, {"draft_id": draft}


@scenario("withdraw_draft_approval", "config.approval_withdraw")
def _withdraw_approval(env: Env) -> Call:
    draft = env.draft()
    env.put(draft)
    env.rest("POST", f"/v1/config/drafts/{draft}/approve", ACME_OTHER, json={})
    return ACME_OTHER, {"draft_id": draft}


def acme_repo(env: Env) -> Remote:
    """acme's config in a local repo as its (public) git source, managed by Tempa (TEMPA-090)."""
    env.monkeypatch.setattr(git_url, "ALLOW_FILE_URLS", True)
    remote = Remote(env.tmp_path / "server")
    remote.commit(tree=acme_config(env.tmp_path / "repo"), at="config")
    set_source(env.db, "acme", git_source(remote.url, auth={"type": "none"}), config_mode="managed")
    env.app.dependency_overrides[get_clients] = lambda: Clients()
    return remote


@scenario("export_config", "config.export")
def _export(env: Env) -> Call:
    acme_repo(env)
    env.publish_a_draft()
    return ACME, {"dry_run": False, "branch": "tempa/audited"}


@scenario("import_config", "config.import")
def _import(env: Env) -> Call:
    acme_repo(env)
    return ACME, {"dry_run": False}


@scenario("switch_config_mode", "config.mode_change")
def _mode(env: Env) -> Call:
    acme_repo(env)
    return ACME, {"mode": "git", "dry_run": False}


@scenario("open_draft_pull_request", "config.pull_request")
def _pull_request(env: Env) -> Call:
    remote = acme_repo(env)
    set_source(
        env.db,
        "acme",
        git_source(remote.url, auth={"type": "none"}),
        config_mode="git",
        config_pull_requests={"enabled": True},
    )
    draft = env.draft()
    env.put(draft)
    return ACME, {"draft_id": draft}


@scenario("rollback_config", "config.rollback")
def _rollback(env: Env) -> Call:
    env.publish_a_draft()
    return ACME, {"sha": "acme-1"}


# --- a person's MCP connections (TEMPA-099) -----------------------------------------------------------------


@scenario("disconnect_mcp_connection", "mcp.token_revoke")
def _disconnect(env: Env) -> Call:
    token, grant = env.mcp_connection()
    return token, {"connection_id": grant}


@scenario("disconnect_tenant_mcp_connection", "mcp.token_revoke")
def _disconnect_any(env: Env) -> Call:
    """acme's platform owner ends Ann's connection (Settings, Connected apps)."""
    _, grant = env.mcp_connection()
    return ACME, {"connection_id": grant}


@scenario("disconnect_mcp_sign_in", "mcp.sign_in_disconnect")
def _disconnect_sign_in(env: Env) -> Call:
    """acme's owner ends their own sign-in to a per-user MCP server (TEMPA-283)."""
    me = env.rest("GET", "/v1/me", ACME)
    seed_sign_in(env.db, "acme", uuid.UUID(me["user_id"]))
    env.db.commit()
    return ACME, {"endpoint": "company-docs"}


# --- devices, tenant settings, the config source (TEMPA-032, 052, 079, 094) ---------------------------------


@scenario("revoke_device", "device.revoke")
def _revoke_device(env: Env) -> Call:
    devices = env.rest("GET", "/v1/devices", ACME)["devices"]
    return ACME, {"device_id": devices[0]["id"]}


def own_decision(env: Env) -> dict[str, Any]:
    """acme's owner has one denied call in the decision log (TEMPA-278)."""
    env.settings.telemetry_pseudonym_secret = SecretStr("exception-secret")
    me = env.rest("GET", "/v1/me", ACME)
    salt = tenant_salt("exception-secret", "acme")
    row = {
        "at": "2026-11-07 10:00:00.000000",
        "session_id": "s1",
        "node": "team-platform",
        "team": "team-platform",
        "harness": "claude-code",
        "tool_name": "Bash",
        "decision": "deny",
        "policy_ids": ["python_uv"],
        "user_hash": pseudonymise(salt, me["user_id"]),
    }
    env.app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: _Rows([row]))
    decision = env.rest("GET", "/v1/me/decisions", ACME)["decisions"][0]
    return {"decision": decision["id"], "at": decision["at"]}


class _Rows:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        return self.rows


def exception_request(env: Env) -> str:
    body = own_decision(env) | {"reason": "audited", "command": "pip list:*"}
    return str(env.rest("POST", "/v1/exception-requests", ACME, json=body)["request"]["id"])


@scenario("request_exception", "exception.request")  # TEMPA-278
def _request_exception(env: Env) -> Call:
    return ACME, own_decision(env) | {"reason": "audited"}


@scenario("withdraw_exception_request", "exception.withdraw")
def _withdraw_exception(env: Env) -> Call:
    return ACME, {"request_id": exception_request(env)}


@scenario("draft_from_exception_request", "exception.draft")
def _draft_exception(env: Env) -> Call:
    return ACME, {"request_id": exception_request(env)}


plain(  # the asks report's Draft this change (#679)
    "draft_from_ask",
    "config.draft_create",
    ACME,
    {
        "kind": "allow",
        "policy_ids": ["tempa/default-decision"],
        "command_shape": "terraform plan",
        "node": "team-data",
    },
)


@scenario("decline_exception_request", "exception.decline")
def _decline_exception(env: Env) -> Call:
    return ACME, {"request_id": exception_request(env), "reason": "no"}


@scenario("revoke_my_device", "device.revoke_own")  # TEMPA-277
def _revoke_my_device(env: Env) -> Call:
    me = env.rest("GET", "/v1/me", ACME)
    device = Device(user_id=uuid.UUID(me["user_id"]), name="owner-laptop")
    env.db.add(device)
    env.db.commit()
    return ACME, {"device_id": str(device.id)}


plain(
    "update_tenant_settings", "tenant.settings_change", ACME, {"changes": {"feature_flags": {"beta": True}}}
)
plain("set_git_source", "config.source_change", ACME, {"url": "https://gitlab.com/acme/public-cfg.git"})
plain("dismiss_onboarding", "tenant.onboarding_change", ACME, {})  # TEMPA-106
# Your own notification settings (TEMPA-279).
plain("set_my_notifications", "notification.settings_change", ACME, {"kinds": {"fleet_alert": False}})


@scenario("sync_config_now", "config.sync")
def _sync(env: Env) -> Call:
    env.monkeypatch.setattr(git_url, "ALLOW_FILE_URLS", True)
    remote = Remote(env.tmp_path / "server")
    remote.commit(tree=acme_config(env.tmp_path / "repo"), at="config")
    set_source(env.db, "acme", git_source(remote.url, auth={"type": "none"}))
    env.app.dependency_overrides[get_clients] = lambda: Clients()
    return ACME, {}


# --- the GitHub App (TEMPA-080) -----------------------------------------------------------------------------


def app_configured(env: Env) -> FakeApp:
    """The GitHub App configured on the installation, with a fake GitHub behind it."""
    env.settings.token_secret = env.settings.token_secret or "test-token-secret-0123456789abcdef-xyz"
    env.settings.github_app_id = "12345"
    env.settings.github_app_slug = "tempa-test"
    env.settings.github_app_private_key = SecretStr(APP_KEY)
    env.settings.github_app_webhook_secret = SecretStr("app-webhook-secret-for-tests")
    env.settings.github_app_client_id = "Iv1.testclient"
    env.settings.github_app_client_secret = SecretStr("client-secret-for-tests")
    fake = FakeApp()
    env.app.dependency_overrides[get_clients] = lambda: Clients(app_api=lambda s: fake)
    return fake


@scenario("start_github_app_install", "github_app.install")
def _start_install(env: Env) -> Call:
    app_configured(env)
    return ACME, {}


@scenario("bind_github_app", "github_app.bind")
def _bind(env: Env) -> Call:
    app_configured(env)
    state = github_app.make_state(env.settings, "acme", "owner@acme.example")
    return ACME, {"installation_id": 77, "state": state, "code": CODE}


@scenario("unbind_github_app", "github_app.unbind")
def _unbind(env: Env) -> Call:
    app_configured(env)
    acme = env.db.get(Tenant, "acme")
    assert acme is not None
    acme.platform_settings = dict(acme.platform_settings or {}) | {
        "github_app": {"installation_id": 77, "account": "acme-org"}
    }
    env.db.commit()
    return ACME, {}


# --- members and invites (TEMPA-064) ------------------------------------------------------------------------

plain(
    "invite_member",
    "member.invite",
    ACME,
    {"node": "team-data", "email": "new@example.com", "role": "developer"},
)
plain(
    "grant_role",
    "member.grant",
    ACME,
    {"node": "team-data", "email": "dev@acme.example", "role": "team_lead"},
)


@scenario("revoke_invite", "member.invite_revoke")
def _revoke_invite(env: Env) -> Call:
    body = {"email": "new@example.com", "role": "developer"}
    env.rest("POST", "/v1/nodes/team-data/invitations", ACME, json=body)
    invitations = env.rest("GET", "/v1/nodes/team-data/members", ACME)["invitations"]
    return ACME, {"invitation_id": invitations[0]["id"]}


@scenario("revoke_role", "member.revoke")
def _revoke_role(env: Env) -> Call:
    body = {"email": "dev@acme.example", "role": "team_lead"}
    env.rest("POST", "/v1/nodes/team-data/members", ACME, json=body)
    return ACME, {"node": "team-data", "user": "dev@acme.example", "role": "team_lead"}


# --- verified domains and join requests (TEMPA-065) ---------------------------------------------------------


@scenario("add_domain", "domain.add")
def _add_domain(env: Env) -> Call:
    env.dns()
    return ACME, {"domain": DOMAIN}


@scenario("verify_domain", "domain.verify")
def _verify_domain(env: Env) -> Call:
    env.domain()
    return ACME, {"domain": DOMAIN}


@scenario("set_domain_policy", "domain.policy_change")
def _domain_policy(env: Env) -> Call:
    env.domain()
    return ACME, {"domain": DOMAIN, "join_policy": "join", "default_node": "team-data"}


@scenario("remove_domain", "domain.remove")
def _remove_domain(env: Env) -> Call:
    env.domain()
    return ACME, {"domain": DOMAIN}


@scenario("approve_join_request", "member.join_approve")
def _approve(env: Env) -> Call:
    return ACME, {"request_id": env.join_request()}


@scenario("deny_join_request", "member.join_deny")
def _deny(env: Env) -> Call:
    return ACME, {"request_id": env.join_request()}


# --- the tenant's secrets (TEMPA-053) -----------------------------------------------------------------------


@scenario("set_tenant_secret", "secret.set")
def _set_secret(env: Env) -> Call:
    env.secrets_on()
    return ACME, {"name": "webhook_secret", "value": "never-shown-value-0123"}


@scenario("delete_tenant_secret", "secret.delete")
def _delete_secret(env: Env) -> Call:
    env.secrets_on()
    env.rest("PUT", "/v1/tenant/secrets/webhook_secret", ACME, json={"value": "never-shown-value-0123"})
    return ACME, {"name": "webhook_secret"}


@scenario("generate_deploy_key", "secret.generate")
def _generate(env: Env) -> Call:
    env.secrets_on()
    return ACME, {}


# --- the operators (TEMPA-055, 057, 117) --------------------------------------------------------------------

plain("suspend_tenant", "tenant.suspend", OPS, {"tenant": "acme"})
plain(
    "set_tenant_operator_settings",
    "tenant.operator_settings_change",
    OPS,
    {"tenant": "acme", "changes": {"limits": {"decide_per_minute": 5}}},
)
plain("run_usage_metering", "usage.meter", OPS, {"tenant": "acme"})  # no ClickHouse: decide calls only
INCIDENT = {"title": "Slow sign-in", "severity": "sev3", "components": ["api"], "message": "Looking into it."}
plain("create_incident", "incident.create", OPS, INCIDENT)


@scenario("post_incident_update", "incident.update")
def _incident_update(env: Env) -> Call:
    incident = env.rest("POST", "/v1/operator/incidents", OPS, json=INCIDENT)
    return OPS, {"incident_id": incident["id"], "message": "Fixed.", "status": "resolved"}


@scenario("reactivate_tenant", "tenant.reactivate")
def _reactivate(env: Env) -> Call:
    env.suspend_acme()
    return OPS, {"tenant": "acme"}


@scenario("delete_tenant", "tenant.delete")
def _delete_tenant(env: Env) -> Call:
    env.suspend_acme()
    return OPS, {"tenant": "acme", "confirm": "acme"}


@scenario("import_tenant", "tenant.import")
def _import_tenant(env: Env) -> Call:
    """acme's export, then acme deleted and purged here, as if the export came from another installation."""
    export = env.rest("POST", "/v1/operator/tenants/acme/export", OPS)
    env.suspend_acme()
    env.app.dependency_overrides[get_telemetry_writer] = FakeWriter
    env.rest("DELETE", "/v1/operator/tenants/acme", OPS, params={"confirm": "acme"})
    with Session(env.owner_engine) as session:
        lifecycle.purge_deleted_tenants(session, home="devleaps", min_age=timedelta(0))
    return OPS, {"export_json": json.dumps(export), "confirm": "acme"}


@scenario("run_telemetry_deletions", "telemetry.delete")
def _telemetry(env: Env) -> Call:
    env.suspend_acme()
    env.rest("DELETE", "/v1/operator/tenants/acme", OPS, params={"confirm": "acme"})  # pending: no writer
    writer = FakeWriter()
    env.app.dependency_overrides[get_telemetry_writer] = lambda: writer
    return OPS, {}


@scenario("yank_library_version", "library.yank")
def _yank_library(env: Env) -> Call:
    seed(env.db, PACK_FIXTURE)
    return OPS, {"pack": "python-basics", "version": "1.1.0", "reason": "broken"}


# --- an MCP OAuth connection moves to another tenant (TEMPA-093) --------------------------------------------


@scenario("switch_tenant", "mcp.tenant_switch")
def _switch(env: Env) -> Call:
    """Ann (Google) in acme and devleaps, with an OAuth connection to acme (test_mcp_tenant_switch.py goes
    through the whole sign-in)."""
    token, _ = env.mcp_connection()
    signed_in(env.owner_engine, ANN, "devleaps")
    return token, {"tenant": "devleaps"}


# --- partner tenants (TEMPA-168) and their content (TEMPA-169) ----------------------------------------------


# --- library subscriptions (TEMPA-118) ----------------------------------------------------------------------


@scenario("subscribe_pack", "library.subscribe")
def _subscribe(env: Env) -> Call:
    seed(env.db, WEB_PACK)
    return ACME, {"pack": "web-basics", "node": "team-platform", "mcp_values": VALUES}


@scenario("set_pack_proposals", "library.proposals")
def _proposals(env: Env) -> Call:
    return ACME, {"subscription_id": env.subscription(), "proposals": False}


@scenario("unsubscribe_pack", "library.unsubscribe")
def _unsubscribe(env: Env) -> Call:
    return ACME, {"subscription_id": env.subscription()}


@scenario("propose_pack_updates", "library.propose")
def _propose(env: Env) -> Call:
    env.subscription()
    seed(env.db, web_version(env.tmp_path, "1.1.0"))
    return ACME, {}


# --- billing, plans, partners and their clients' branding: the cloud module's (its tests) -----------------


# --- audit forwarding (TEMPA-133) ---------------------------------------------------------------------------

SIEM = {"kind": "webhook", "url": "https://siem.example.com/tempa"}


def audit_webhook_secret(env: Env) -> None:
    env.secrets_on()
    env.rest("PUT", "/v1/tenant/secrets/audit_webhook_secret", ACME, json={"value": "s" * 32})


@scenario("set_audit_forwarding", "audit.forwarding_change")
def _set_forwarding(env: Env) -> Call:
    audit_webhook_secret(env)
    return ACME, SIEM


@scenario("remove_audit_forwarding", "audit.forwarding_change")
def _remove_forwarding(env: Env) -> Call:
    audit_webhook_secret(env)
    env.rest("PUT", "/v1/tenant/audit/forwarding", ACME, json=SIEM)
    return ACME, {}


AZURE = {"organization": "example"}


def pull_request_token(env: Env) -> None:
    env.secrets_on()
    env.rest("PUT", "/v1/tenant/secrets/pull_request_token:example", ACME, json={"value": "t" * 52})


@scenario("set_git_connection", "git_connection.change")
def _set_connection(env: Env) -> Call:
    pull_request_token(env)
    return ACME, AZURE


@scenario("remove_git_connection", "git_connection.change")
def _remove_connection(env: Env) -> Call:
    pull_request_token(env)
    made = env.rest("PUT", "/v1/trail-checks/connections", ACME, json=AZURE)
    return ACME, {"connection": made["connections"][0]["id"]}


# --- the checks ---------------------------------------------------------------------------------------------


def test_every_write_tool_has_a_scenario() -> None:
    assert set(SCENARIOS) == WRITE_TOOLS | ACTION_TOOLS


def newest_id(db: Session) -> int:
    db.expire_all()
    return int(db.scalar(select(func.coalesce(func.max(AuditLog.id), 0))) or 0)


@pytest.mark.parametrize("tool", sorted(SCENARIOS))
def test_every_write_tool_is_audited_with_channel_mcp(
    tool: str,
    world: dict[str, Any],  # noqa: F811
    client: TestClient,
    db: Session,
    app: FastAPI,
    settings: Settings,
    tmp_path: Path,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    action, arrange = SCENARIOS[tool]
    assert_audited(Env(client, db, app, settings, tmp_path, owner_engine, monkeypatch), tool, action, arrange)


def assert_audited(env: Env, tool: str, action: str, arrange: Scenario) -> None:
    """Arrange the scenario, call the tool over MCP, and find its audit entries, all on channel `mcp`. The
    modules' tools use it too (the cloud module's: modules/cloud/tests)."""
    token, arguments = arrange(env)
    before = newest_id(env.db)
    ok, body = call(env.client, token, tool, **arguments)
    TRACKER.clear()
    assert ok, body
    env.db.expire_all()
    rows = env.db.scalars(select(AuditLog).where(AuditLog.id > before, AuditLog.action == action)).all()
    assert rows, f"{tool} wrote no {action} audit entry"
    assert {r.channel for r in rows} == {"mcp"}, f"{tool}: {[(r.tenant_id, r.channel) for r in rows]}"
