"""Config sync, versions and rollback (TEMPA-007), per tenant (TEMPA-052) with its own credentials and
webhook secret (TEMPA-079)."""

import asyncio
import base64
import hashlib
import hmac
import io
import json
import os
import shutil
import tarfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import Asset, Assignment, AuditLog, ConfigVersion, Node, Tenant
from tempa_api.routes import config as config_routes
from tempa_api.routes.config import (
    Clients,
    catch_up_bounded,
    catch_up_once,
    due,
    get_clients,
    seconds_to_next,
    sync_intervals,
)
from tempa_api.secret_store import kek_provider
from tempa_api.services import publish, tenant_secrets, tenant_settings
from tempa_api.services.github import extract_tarball
from tempa_api.services.sync_status import REPLICA, TRACKER, failure
from tempa_api.services.tenant_settings import ConfigSourceSettings
from tempa_api.services.users import ensure_tenant
from tempa_config import wasm
from tests.auth_helpers import auth, entra_token

FIXTURES = Path(__file__).parent / "fixtures" / "config"
SECRET = "webhook-secret"
REPO = "Devleaps/tempa-config-example"
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])


INSTALLATION_TOKEN = "installation-token"


class FakeGitHub:
    """Serves a config tree per sha and records commit statuses, and which tokens clients were made with."""

    def __init__(self) -> None:
        self.trees: dict[str, Path] = {}
        self.statuses: list[tuple[str, str, str]] = []
        self.heads: dict[str, str] = {}
        self.tokens: list[str] = []

    def client(self, token: str) -> "FakeGitHub":
        self.tokens.append(token)
        return self

    def head(self, repo: str, branch: str) -> str:
        return self.heads.get(f"{repo}@{branch}") or self.heads[branch]

    def fetch(self, repo: str, sha: str, dest: Path) -> None:
        shutil.copytree(self.trees[sha], dest, dirs_exist_ok=True)

    def set_status(self, repo: str, sha: str, state: str, description: str, target_url: str) -> None:
        self.statuses.append((sha, state, description))


def via(fake: FakeGitHub) -> Clients:
    """The clients a sync uses, with `fake` as GitHub (whatever the token)."""
    return Clients(github=fake.client)


@pytest.fixture
def github(app: FastAPI, settings: Settings, tmp_path: Path) -> FakeGitHub:
    settings.github_webhook_secret = SECRET
    settings.github_token = INSTALLATION_TOKEN
    settings.config_repo = REPO
    fake = FakeGitHub()
    valid = FIXTURES / "valid"
    fake.trees["good1"] = valid
    second = tmp_path / "good2"
    shutil.copytree(valid, second)
    (second / "standards" / "nextjs.md").write_text("# Next.js\n")
    fake.trees["good2"] = second
    bad = tmp_path / "bad"
    shutil.copytree(valid, bad)
    shutil.copytree(FIXTURES / "invalid" / "locked-override" / "overlay", bad, dirs_exist_ok=True)
    fake.trees["bad"] = bad
    app.dependency_overrides[get_clients] = lambda: via(fake)
    return fake


def push(
    client: TestClient, sha: str, *, repo: str = REPO, ref: str = "refs/heads/main", secret: str = SECRET
) -> httpx2.Response:
    body = json.dumps(
        {"ref": ref, "after": sha, "repository": {"full_name": repo}, "pusher": {"name": "joost"}}
    ).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    response: httpx2.Response = client.post(
        "/v1/config/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "push",
            "X-Hub-Signature-256": signature,
            "Content-Type": "application/json",
        },
    )
    return response


def home(settings: Settings) -> ConfigSourceSettings:
    """The home tenant's config source from the environment (TEMPA_CONFIG_*), as it applies without one in
    the database."""
    origin = tenant_settings.environment_defaults(settings).config_source
    assert isinstance(origin, ConfigSourceSettings)
    return origin


def live_sha(db: Session) -> str | None:
    db.expire_all()
    tenant = db.get(Tenant, "devleaps")
    if tenant is None or tenant.live_config_version_id is None:
        return None
    version = db.get(ConfigVersion, tenant.live_config_version_id)
    return version.git_sha if version else None


def audit_actions(db: Session) -> list[str]:
    return list(
        db.scalars(select(AuditLog.action).where(AuditLog.action.like("config.%")).order_by(AuditLog.id))
    )


# --- webhook ----------------------------------------------------------------------------------------------


def test_rejects_bad_signature(client: TestClient, github: FakeGitHub) -> None:
    assert push(client, "good1", secret="wrong").status_code == 401


def test_ping(client: TestClient, github: FakeGitHub) -> None:
    body = b"{}"
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    response = client.post(
        "/v1/config/webhook", content=body, headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": sig}
    )
    assert response.json() == {"status": "pong"}


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [({"repo": "Devleaps/other"}, "repo"), ({"ref": "refs/heads/feature"}, "ref")],
)
def test_ignores_other_repos_and_branches(
    client: TestClient, github: FakeGitHub, db: Session, kwargs: dict[str, Any], reason: str
) -> None:
    response = push(client, "good1", **kwargs)
    assert response.json()["status"] == "ignored"
    assert reason in response.json()["reason"]
    assert live_sha(db) is None


def test_valid_push_is_published(client: TestClient, github: FakeGitHub, db: Session) -> None:
    response = push(client, "good1")
    assert response.status_code == 202
    assert live_sha(db) == "good1"
    assert github.statuses == [
        ("good1", "pending", "Tempa is validating this config"),
        ("good1", "success", "Published as the live Tempa config"),
    ]
    assert {n.key for n in db.scalars(select(Node))} >= {"devleaps", "team-platform"}
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.git_sha == "good1"))
    assert version is not None and version.snapshot is not None
    assets = {
        (a.kind, a.name) for a in db.scalars(select(Asset).where(Asset.config_version_id == version.id))
    }
    assert ("skill", "tdd-workflow") in assets and ("bundle", "universal") in assets
    assert db.scalars(select(Assignment).where(Assignment.setting_key == "policies")).first() is not None
    assert audit_actions(db) == ["config.publish"]
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and (entry.actor, entry.target, entry.channel) == (
        "github:joost",
        "good1",
        "webhook",
    )


@pytest.mark.skipif(wasm.opa_binary() is None, reason="opa is not installed (CI installs it)")
def test_policies_opa_cannot_build_publish_with_a_warning(
    client: TestClient, github: FakeGitHub, db: Session, tmp_path: Path
) -> None:
    """A config repo whose Rego regopy accepts but OPA rejects (an unused variable) stays publishable: the
    CLI then asks /v1/decide instead of evaluating locally (TEMPA-123)."""
    tree = tmp_path / "opa-warning"
    shutil.copytree(FIXTURES / "valid", tree)
    (tree / "policies" / "universal" / "printenv.rego").write_text(
        "package universal\n\nimport rego.v1\n\n"
        "# METADATA\n# title: printenv\n# description: Prints the environment.\n"
        "# custom:\n#   decision: allow\n"
        'decisions[decision] if {\n\tinput.parsed.executable == "printenv"\n'
        '\tevery key, value in input.parsed.options {\n\t\tvalue != "PATH"\n\t}\n'
        '\tdecision := {"action": "allow"}\n}\n'
    )
    github.trees["warn1"] = tree
    assert push(client, "warn1").status_code == 202
    assert live_sha(db) == "warn1"
    [(_, state, description)] = [s for s in github.statuses if s[1] != "pending"]
    assert state == "success"
    assert description.startswith("Published as the live Tempa config, 1 warning: ")
    assert "does not compile to WebAssembly" in description
    assert len(description) <= 140  # GitHub's limit for a status description
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.git_sha == "warn1"))
    assert version is not None and version.status == "live"
    assert [e["level"] for e in version.errors] == ["warning"]


def test_invalid_push_keeps_previous_version_live(
    client: TestClient, github: FakeGitHub, db: Session
) -> None:
    push(client, "good1")
    push(client, "bad")
    assert live_sha(db) == "good1"
    bad = db.scalar(select(ConfigVersion).where(ConfigVersion.git_sha == "bad"))
    assert bad is not None and bad.status == "invalid"
    assert any("locked at 'devleaps'" in e["message"] for e in bad.errors)
    sha, state, description = github.statuses[-1]
    assert (sha, state) == ("bad", "failure")
    assert description.startswith("1 error(s), previous version stays live: nodes/opco-nl/")
    assert audit_actions(db) == ["config.publish", "config.rejected"]


def test_new_version_supersedes_the_old(client: TestClient, github: FakeGitHub, db: Session) -> None:
    push(client, "good1")
    push(client, "good2")
    assert live_sha(db) == "good2"
    statuses = {v.git_sha: v.status for v in db.scalars(select(ConfigVersion))}
    assert statuses == {"good1": "superseded", "good2": "live"}


def test_redelivered_webhook_is_idempotent(client: TestClient, github: FakeGitHub, db: Session) -> None:
    push(client, "good1")
    push(client, "good1")
    assert len(db.scalars(select(ConfigVersion)).all()) == 1
    assert audit_actions(db) == ["config.publish"]


# --- catch-up ---------------------------------------------------------------------------------------------


def test_catch_up_publishes_a_head_no_webhook_delivered(
    github: FakeGitHub, settings: Settings, db: Session
) -> None:
    github.heads["main"] = "good1"
    result = publish.catch_up(db, settings, github, home(settings), tenant_id="devleaps")
    assert result is not None and result.published
    assert live_sha(db) == "good1"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and (entry.actor, entry.channel) == ("tempa:catch-up", "catch-up")


def test_catch_up_skips_a_known_head(
    client: TestClient, github: FakeGitHub, settings: Settings, db: Session
) -> None:
    push(client, "good1")
    github.heads["main"] = "good1"
    assert publish.catch_up(db, settings, github, home(settings), tenant_id="devleaps") is None
    assert audit_actions(db) == ["config.publish"]


def test_catch_up_does_not_retry_an_invalid_head(github: FakeGitHub, settings: Settings, db: Session) -> None:
    github.heads["main"] = "bad"
    result = publish.catch_up(db, settings, github, home(settings), tenant_id="devleaps")
    assert result is not None and not result.published
    assert publish.catch_up(db, settings, github, home(settings), tenant_id="devleaps") is None
    assert audit_actions(db) == ["config.rejected"]


def test_catch_up_at_startup_revalidates_a_head_an_older_version_rejected(
    github: FakeGitHub, settings: Settings, db: Session
) -> None:
    # An older tempa-api did not know a setting and stored the (valid) head as invalid.
    ensure_tenant(db, "devleaps")
    db.add(
        ConfigVersion(tenant_id="devleaps", git_sha="good1", status="invalid", errors=[{"message": "old"}])
    )
    db.commit()
    github.heads["main"] = "good1"
    assert publish.catch_up(db, settings, github, home(settings), tenant_id="devleaps") is None
    result = publish.catch_up(db, settings, github, home(settings), tenant_id="devleaps", revalidate=True)
    assert result is not None and result.published
    assert live_sha(db) == "good1"
    assert (
        publish.catch_up(db, settings, github, home(settings), tenant_id="devleaps", revalidate=True) is None
    )


def test_catch_up_once_logs_and_survives_a_github_error(
    github: FakeGitHub, settings: Settings, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    catch_up_once(settings, "devleaps", clients=via(github))  # no head configured: the fake raises KeyError
    assert "config catch-up failed" in caplog.text
    assert live_sha(db) is None


def test_the_sync_loop_records_every_run_for_the_operator(
    github: FakeGitHub, settings: Settings, client: TestClient
) -> None:
    """TEMPA-057: the operator's health view shows each tenant's last run and last error (per replica)."""
    TRACKER.clear()
    catch_up_once(settings, "devleaps", clients=via(github))  # no head: KeyError
    state = TRACKER.of("devleaps")
    assert state is not None and state["replica"] == REPLICA
    assert state["last_run"]["outcome"] == "error" and state["last_error"]["error"] == "KeyError: 'main'"
    github.heads["main"] = "good1"
    catch_up_once(settings, "devleaps", clients=via(github))
    state = TRACKER.of("devleaps")
    assert state is not None
    assert (state["last_run"]["outcome"], state["last_run"]["version"]) == ("ingested", "good1")
    assert state["last_run"]["status"] == "live" and state["last_error"]["outcome"] == "error"
    catch_up_once(settings, "devleaps", clients=via(github))
    assert TRACKER.of("devleaps")["last_run"]["outcome"] == "up_to_date"  # type: ignore[index]
    assert push(client, "good2").json()["status"] == "accepted"
    webhook = TRACKER.of("devleaps")["last_run"]  # type: ignore[index]
    assert (webhook["trigger"], webhook["outcome"], webhook["version"]) == ("webhook", "ingested", "good2")
    catch_up_once(settings, "acme", clients=via(github))  # no config source for acme: nothing to do
    assert TRACKER.of("acme")["last_run"]["outcome"] == "skipped"  # type: ignore[index]
    TRACKER.clear()


def test_a_sync_failure_never_shows_a_query_string() -> None:
    error = failure(RuntimeError("GET https://codeload.example/x.tar.gz?token=secret failed"))
    assert "secret" not in error and error.startswith("RuntimeError: GET https://codeload.example/x.tar.gz?")


# --- the tenant a config belongs to (TEMPA-050) -----------------------------------------------------------


def test_the_env_configured_repo_publishes_into_the_home_tenant(
    github: FakeGitHub, settings: Settings, db: Session
) -> None:
    settings.tenant_id = "devleaps"
    github.heads["main"] = "good1"
    catch_up_once(settings, "devleaps", clients=via(github))
    assert live_sha(db) == "good1"
    assert db.scalars(select(ConfigVersion.tenant_id)).all() == ["devleaps"]


def test_ingest_publishes_into_the_tenant_it_is_given(
    github: FakeGitHub, settings: Settings, db: Session, tmp_path: Path
) -> None:
    acme = tmp_path / "acme"
    shutil.copytree(FIXTURES / "valid", acme)
    tenant_file = acme / "tenant.yaml"
    tenant_file.write_text(tenant_file.read_text().replace("id: devleaps", "id: acme"))
    github.trees["acme1"] = acme
    publish.ingest(db, settings, github, "acme/tempa-config", "acme1", "t", tenant_id="acme")
    publish.ingest(db, settings, github, REPO, "good1", "t", tenant_id="devleaps")

    versions = {(v.tenant_id, v.git_sha, v.status) for v in db.scalars(select(ConfigVersion))}
    assert versions == {("acme", "acme1", "live"), ("devleaps", "good1", "live")}
    acme_nodes = db.scalars(select(Node.key).where(Node.tenant_id == "acme")).all()
    assert "team-platform" in acme_nodes


def test_ingest_refuses_a_config_of_another_tenant(
    github: FakeGitHub, settings: Settings, db: Session
) -> None:
    result = publish.ingest(db, settings, github, REPO, "good1", "t", tenant_id="acme")
    assert not result.published
    assert result.version.tenant_id == "acme"
    assert any("tenant id must be 'acme'" in i.message for i in result.issues)
    assert live_sha(db) is None


# --- versions and rollback ---------------------------------------------------------------------------------


def test_list_versions(client: TestClient, github: FakeGitHub) -> None:
    push(client, "good1")
    push(client, "bad")
    versions = client.get("/v1/config/versions", headers=auth(OWNER)).json()["versions"]
    assert [(v["sha"], v["status"], v["live"]) for v in versions] == [
        ("bad", "invalid", False),
        ("good1", "live", True),
    ]
    detail = client.get("/v1/config/versions/bad", headers=auth(OWNER)).json()
    assert detail["errors"][0]["file"] == "nodes/opco-nl/dept-delivery/team-platform/node.yaml"


def test_rollback(client: TestClient, github: FakeGitHub, db: Session) -> None:
    push(client, "good1")
    push(client, "good2")
    response = client.post("/v1/config/rollback", json={"sha": "good1"}, headers=auth(OWNER))
    assert response.status_code == 200, response.text
    assert response.json()["live"] is True
    assert live_sha(db) == "good1"
    assert audit_actions(db) == ["config.publish", "config.publish", "config.rollback"]
    rollback = db.scalar(select(AuditLog).where(AuditLog.action == "config.rollback"))
    assert rollback is not None and rollback.details["previous"] == "good2"
    assert rollback.actor == "owner@example.com"
    assert audit.verify(db).ok


def test_cannot_roll_back_to_an_invalid_version(client: TestClient, github: FakeGitHub) -> None:
    push(client, "good1")
    push(client, "bad")
    assert client.post("/v1/config/rollback", json={"sha": "bad"}, headers=auth(OWNER)).status_code == 409
    assert client.post("/v1/config/rollback", json={"sha": "nope"}, headers=auth(OWNER)).status_code == 404


def test_only_platform_owner_rolls_back(client: TestClient, github: FakeGitHub) -> None:
    push(client, "good1")
    assert (
        client.post("/v1/config/rollback", json={"sha": "good1"}, headers=auth(NL_ADMIN)).status_code == 403
    )


# --- overlay -----------------------------------------------------------------------------------------------

OVERLAY = "Devleaps/tempa-config-example-demo"
OVERLAY_SHA = "0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f"
DEMO_OPCO = "kind: opco\nid: demo\nname: Demo\n"
DEMO_TEAM = "kind: team\nid: demo-dev\nname: Demo dev\nrepos:\n  - github.com/Devleaps/bookshop-api\n"


@pytest.fixture
def overlay(github: FakeGitHub, settings: Settings, tmp_path: Path) -> FakeGitHub:
    settings.config_overlay_repo = OVERLAY
    tree = tmp_path / "overlay"
    (tree / "nodes" / "demo" / "demo-dev").mkdir(parents=True)
    (tree / "nodes" / "demo" / "node.yaml").write_text(DEMO_OPCO)
    (tree / "nodes" / "demo" / "demo-dev" / "node.yaml").write_text(DEMO_TEAM)
    (tree / "README.md").write_text("# Demo overlay\n")
    github.trees[OVERLAY_SHA] = tree
    github.heads[f"{OVERLAY}@main"] = OVERLAY_SHA
    github.heads[f"{REPO}@main"] = "good1"
    return github


def overlay_tree(github: FakeGitHub, tmp_path: Path, sha: str, files: dict[str, str]) -> None:
    tree = tmp_path / sha
    for rel, content in files.items():
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(content)
    github.trees[sha] = tree


def test_push_to_the_config_repo_publishes_it_with_the_overlay(
    client: TestClient, overlay: FakeGitHub, db: Session
) -> None:
    push(client, "good1")
    key = f"good1+{OVERLAY_SHA[:12]}"
    assert live_sha(db) == key
    assert {n.key for n in db.scalars(select(Node))} >= {"team-platform", "demo", "demo-dev"}
    # Both commits get the status.
    assert {(sha, state) for sha, state, _ in overlay.statuses} == {
        ("good1", "pending"),
        ("good1", "success"),
        (OVERLAY_SHA, "pending"),
        (OVERLAY_SHA, "success"),
    }
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.git_sha == key))
    assert version is not None and version.snapshot is not None
    nodes = version.snapshot["nodes"]
    assert nodes["demo-dev"]["source"] == (
        f"https://github.com/{OVERLAY}/blob/main/nodes/demo/demo-dev/node.yaml"
    )
    assert nodes["team-platform"]["source"] == "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and entry.target == key and entry.details["overlay"] == OVERLAY


def test_push_to_the_overlay_publishes_it_with_the_config_repo_head(
    client: TestClient, overlay: FakeGitHub, db: Session, tmp_path: Path
) -> None:
    second = "1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e"
    overlay_tree(overlay, tmp_path, second, {"nodes/demo/node.yaml": DEMO_OPCO})
    response = push(client, second, repo=OVERLAY)
    assert response.json()["status"] == "accepted"
    assert live_sha(db) == f"good1+{second[:12]}"


def test_overlay_that_overwrites_or_leaves_nodes_is_rejected(
    client: TestClient, overlay: FakeGitHub, db: Session, tmp_path: Path
) -> None:
    bad = "2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d"
    overlay_tree(
        overlay,
        tmp_path,
        bad,
        {"nodes/opco-nl/node.yaml": "kind: opco\nid: opco-nl\nname: Taken\n", "tenant.yaml": "id: x\n"},
    )
    push(client, bad, repo=OVERLAY)
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.git_sha == f"good1+{bad[:12]}"))
    assert version is not None and version.status == "invalid"
    assert sorted((e["file"], e["message"]) for e in version.errors) == [
        (f"{OVERLAY}:nodes/opco-nl/node.yaml", "the config repo already has this file; an overlay only adds"),
        (f"{OVERLAY}:tenant.yaml", "an overlay may only add files under nodes/"),
    ]
    assert live_sha(db) is None


def test_overlay_validation_errors_name_the_overlay_repo(
    client: TestClient, overlay: FakeGitHub, db: Session, tmp_path: Path
) -> None:
    bad = "3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c"
    overlay_tree(overlay, tmp_path, bad, {"nodes/demo/node.yaml": DEMO_OPCO + "settings:\n  bogus: 1\n"})
    push(client, bad, repo=OVERLAY)
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.git_sha == f"good1+{bad[:12]}"))
    assert version is not None and version.status == "invalid"
    assert all(e["file"] == f"{OVERLAY}:nodes/demo/node.yaml" for e in version.errors)


def test_catch_up_ingests_both_heads(overlay: FakeGitHub, settings: Settings, db: Session) -> None:
    result = publish.catch_up(db, settings, overlay, home(settings), tenant_id="devleaps")
    assert result is not None and result.published
    assert live_sha(db) == f"good1+{OVERLAY_SHA[:12]}"
    assert publish.catch_up(db, settings, overlay, home(settings), tenant_id="devleaps") is None


def test_versions_show_both_shas_and_the_full_key_is_exact(
    client: TestClient, overlay: FakeGitHub, db: Session, tmp_path: Path
) -> None:
    second = "1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e"
    overlay_tree(overlay, tmp_path, second, {"nodes/demo/node.yaml": DEMO_OPCO})
    push(client, "good1")
    push(client, second, repo=OVERLAY)
    key = f"good1+{OVERLAY_SHA[:12]}"
    detail = client.get(f"/v1/config/versions/{key}", headers=auth(OWNER)).json()
    assert (detail["base_sha"], detail["overlay_sha"], detail["overlay_repo"]) == (
        "good1",
        OVERLAY_SHA[:12],
        OVERLAY,
    )
    # The config sha alone is in both versions.
    assert client.get("/v1/config/versions/good1", headers=auth(OWNER)).status_code == 409
    rollback = client.post("/v1/config/rollback", json={"sha": key}, headers=auth(OWNER))
    assert rollback.status_code == 200 and live_sha(db) == key


def test_without_an_overlay_versions_have_no_overlay_sha(client: TestClient, github: FakeGitHub) -> None:
    push(client, "good1")
    detail = client.get("/v1/config/versions/good1", headers=auth(OWNER)).json()
    assert (detail["base_sha"], detail["overlay_sha"], detail["overlay_repo"]) == ("good1", None, None)


# --- per-tenant config sources (TEMPA-052) -----------------------------------------------------------------

ACME_REPO = "acme/tempa-config"


@pytest.fixture
def acme(github: FakeGitHub, db: Session, tmp_path: Path) -> FakeGitHub:
    """A second tenant with its own config repo in its platform settings, next to the env-configured home."""
    tree = tmp_path / "acme-tree"
    shutil.copytree(FIXTURES / "valid", tree)
    tenant_file = tree / "tenant.yaml"
    tenant_file.write_text(tenant_file.read_text().replace("id: devleaps", "id: acme"))
    github.trees["acme1"] = tree
    github.heads[f"{ACME_REPO}@main"] = "acme1"
    github.heads[f"{REPO}@main"] = "good1"
    source = {"kind": "github", "repo": ACME_REPO, "branch": "main", "sync_interval_seconds": 60}
    db.add(Tenant(id="acme", name="Acme", platform_settings={"config_source": source}))
    db.commit()
    return github


ACME_TOKEN = "acme-own-token-0123456789"
ACME_SECRET = "acme-webhook-secret-0123456789"


def store_secret(db: Session, settings: Settings, tenant: str, name: str, value: str) -> None:
    """A tenant secret in the encrypted store (the store is turned on with a throwaway KEK)."""
    if settings.secrets_kek is None:
        settings.secrets_kek = SecretStr(base64.b64encode(os.urandom(32)).decode())
    kek = kek_provider(settings)
    ensure_tenant(db, tenant)
    tenant_secrets.put(db, kek, tenant, name, tenant_secrets.prepare(name, value, None), "test")
    db.commit()


@pytest.fixture
def own_credentials(acme: FakeGitHub, db: Session, settings: Settings) -> None:
    """TEMPA-079: acme has Git credentials of its own (a git_token) and its own webhook secret, so it may have
    a config source like the home tenant."""
    store_secret(db, settings, "acme", "git_token", ACME_TOKEN)
    store_secret(db, settings, "acme", "webhook_secret", ACME_SECRET)


def versions_by_tenant(db: Session) -> set[tuple[str, str, str]]:
    db.expire_all()
    return {(v.tenant_id, v.source_ref, v.status) for v in db.scalars(select(ConfigVersion))}


def test_another_tenants_stored_source_is_not_synced_with_the_shared_token(
    client: TestClient, acme: FakeGitHub, settings: Settings, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """Until a tenant has Git credentials of its own (TEMPA-053), only the home tenant's source is synced; a
    source written for another tenant (with SQL, the API refuses it) is skipped with a warning."""
    assert sync_intervals(settings) == {"devleaps": 300}
    assert "acme has a config source but no Git credentials of its own" in caplog.text
    response = push(client, "acme1", repo=ACME_REPO)
    assert response.json() == {"status": "ignored", "reason": f"repo {ACME_REPO}"}
    catch_up_once(settings, "acme", clients=via(acme))
    assert versions_by_tenant(db) == set()
    assert push(client, "good1").json()["status"] == "accepted"  # the home tenant is unchanged
    assert versions_by_tenant(db) == {("devleaps", "good1", "live")}


def test_the_webhook_routes_each_repo_to_its_tenant(
    client: TestClient, acme: FakeGitHub, db: Session, own_credentials: None
) -> None:
    assert push(client, "good1").json()["status"] == "accepted"
    response = push(client, "acme1", repo="ACME/tempa-config", secret=ACME_SECRET)
    assert response.json()["status"] == "accepted"
    assert versions_by_tenant(db) == {("devleaps", "good1", "live"), ("acme", "acme1", "live")}
    published = db.scalars(select(AuditLog).where(AuditLog.action == "config.publish")).all()
    assert {(e.tenant_id, e.target) for e in published} == {("devleaps", "good1"), ("acme", "acme1")}
    assert audit.verify(db).ok
    # Each tenant's repo is read with its own token: the home tenant's with the installation's.
    assert acme.tokens == [INSTALLATION_TOKEN, ACME_TOKEN]


def test_each_tenants_push_is_verified_with_its_own_webhook_secret(
    client: TestClient, acme: FakeGitHub, db: Session, own_credentials: None
) -> None:
    """TEMPA-053 follow-up 2: routed by repo first, then verified with that tenant's webhook_secret."""
    assert push(client, "acme1", repo=ACME_REPO, secret=SECRET).status_code == 401  # the installation's
    assert push(client, "good1", secret=ACME_SECRET).status_code == 401  # another tenant's
    assert versions_by_tenant(db) == set()
    assert push(client, "acme1", repo=ACME_REPO, secret=ACME_SECRET).status_code == 202
    assert push(client, "good1", secret=SECRET).status_code == 202
    assert versions_by_tenant(db) == {("devleaps", "good1", "live"), ("acme", "acme1", "live")}


def test_a_tenant_without_a_webhook_secret_gets_no_push_through(
    client: TestClient, acme: FakeGitHub, db: Session, settings: Settings
) -> None:
    """A tenant with its own token but no webhook secret: every push to its repo is refused (it still has the
    catch-up); the installation's secret never verifies another tenant's push."""
    store_secret(db, settings, "acme", "git_token", ACME_TOKEN)
    assert push(client, "acme1", repo=ACME_REPO, secret=SECRET).status_code == 401
    catch_up_once(settings, "acme", clients=via(acme))
    assert versions_by_tenant(db) == {("acme", "acme1", "live")}
    assert acme.tokens == [ACME_TOKEN]


def test_the_home_tenants_own_secrets_win_over_the_installations(
    client: TestClient, github: FakeGitHub, db: Session, settings: Settings
) -> None:
    store_secret(db, settings, "devleaps", "git_token", "home-own-token-0123")
    store_secret(db, settings, "devleaps", "webhook_secret", "home-webhook-secret-0123456789")
    assert push(client, "good1", secret=SECRET).status_code == 401
    assert push(client, "good1", secret="home-webhook-secret-0123456789").status_code == 202
    assert github.tokens == ["home-own-token-0123"]
    assert live_sha(db) == "good1"


def test_a_push_to_a_repo_no_tenant_has_is_ignored_and_logged(
    client: TestClient, acme: FakeGitHub, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    response = push(client, "acme1", repo="someone/else")
    assert response.status_code == 202 and response.json()["status"] == "ignored"
    assert "no tenant has 'someone/else'" in caplog.text
    assert versions_by_tenant(db) == set()


def test_a_repo_two_tenants_claim_is_not_routed(
    client: TestClient, acme: FakeGitHub, db: Session, caplog: pytest.LogCaptureFixture, own_credentials: None
) -> None:
    row = db.get(Tenant, "acme")
    assert row is not None
    row.platform_settings = {"config_source": {"kind": "github", "repo": REPO}}
    db.commit()
    assert "several tenants" in push(client, "good1").json()["reason"]
    assert "config source of several tenants" in caplog.text
    assert versions_by_tenant(db) == set()


def test_the_branch_is_the_tenants(
    client: TestClient, acme: FakeGitHub, db: Session, own_credentials: None
) -> None:
    row = db.get(Tenant, "acme")
    assert row is not None
    row.platform_settings = {"config_source": {"kind": "github", "repo": ACME_REPO, "branch": "release"}}
    db.commit()
    assert push(client, "acme1", repo=ACME_REPO, secret=ACME_SECRET).json()["status"] == "ignored"
    response = push(client, "acme1", repo=ACME_REPO, ref="refs/heads/release", secret=ACME_SECRET)
    assert response.json()["status"] == "accepted"
    assert versions_by_tenant(db) == {("acme", "acme1", "live")}


def test_a_stored_source_replaces_the_home_tenants_environment(
    client: TestClient, acme: FakeGitHub, db: Session
) -> None:
    db.add(
        Tenant(
            id="devleaps", name="Devleaps", platform_settings={"config_source": {"repo": "Devleaps/cfg-2"}}
        )
    )
    db.commit()
    assert push(client, "good1").json()["status"] == "ignored"  # TEMPA_CONFIG_REPO no longer applies
    assert push(client, "good1", repo="Devleaps/cfg-2").json()["status"] == "accepted"
    assert versions_by_tenant(db) == {("devleaps", "good1", "live")}


def test_the_catch_up_runs_per_tenant_with_its_own_source(
    acme: FakeGitHub, settings: Settings, db: Session, own_credentials: None
) -> None:
    assert sync_intervals(settings) == {"acme": 60, "devleaps": 300}
    catch_up_once(settings, "acme", clients=via(acme))
    assert versions_by_tenant(db) == {("acme", "acme1", "live")}
    catch_up_once(settings, "devleaps", clients=via(acme))
    assert versions_by_tenant(db) == {("acme", "acme1", "live"), ("devleaps", "good1", "live")}
    entry = db.scalar(select(AuditLog).where(AuditLog.tenant_id == "acme"))
    assert entry is not None and (entry.actor, entry.channel) == ("tempa:catch-up", "catch-up")


def test_a_tenant_without_a_config_source_is_not_synced(
    acme: FakeGitHub, settings: Settings, db: Session
) -> None:
    db.add(Tenant(id="globex", name="Globex"))
    db.commit()
    assert "globex" not in sync_intervals(settings)
    catch_up_once(settings, "globex", clients=via(acme))
    assert versions_by_tenant(db) == set()


def test_the_catch_up_schedule() -> None:
    intervals = {"acme": 60, "devleaps": 300, "off": 0}
    assert due(intervals, {}, 1000.0) == ["acme", "devleaps"]  # at startup, every tenant with an interval
    last = {"acme": 1000.0, "devleaps": 1000.0}
    assert due(intervals, last, 1059.0) == []
    assert due(intervals, last, 1060.0) == ["acme"]
    assert seconds_to_next(intervals, last, 1010.0) == 50.0
    assert seconds_to_next({"devleaps": 300}, {"devleaps": 1000.0}, 1010.0) == 60.0  # new sources: a minute
    assert seconds_to_next(intervals, {"acme": 0.0}, 1000.0) == 1.0
    assert seconds_to_next({}, {}, 0.0) == 60.0


def test_a_slow_source_does_not_hold_up_the_other_tenants(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEMPA-235: the catch-up loop waited for each tenant in turn: one slow Git server stalled them all."""
    release = threading.Event()
    started: list[str] = []

    def slow(_settings: Settings, tenant: str, **_: Any) -> None:
        started.append(tenant)
        if tenant == "slow":
            release.wait(10)

    monkeypatch.setattr(config_routes, "catch_up_once", slow)

    async def loop_round() -> float:
        running: dict[str, asyncio.Future[None]] = {}
        began = time.monotonic()
        for tenant in ("slow", "fast"):
            await catch_up_bounded(settings, tenant, Clients(), False, running, timeout=0.2)
        await catch_up_bounded(settings, "slow", Clients(), False, running, timeout=0.2)  # still running
        took = time.monotonic() - began
        release.set()
        await running["slow"]
        return took

    took = asyncio.run(loop_round())
    assert took < 2 and started == ["slow", "fast"]


# --- tarball extraction ------------------------------------------------------------------------------------


def test_extract_tarball_strips_the_top_folder_and_skips_links(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in [
            ("org-repo-abc/tenant.yaml", b"id: x\n"),
            ("org-repo-abc/nodes/a/node.yaml", b"k\n"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("org-repo-abc/evil")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
    extract_tarball(buf.getvalue(), tmp_path)
    assert (tmp_path / "tenant.yaml").read_text() == "id: x\n"
    assert (tmp_path / "nodes" / "a" / "node.yaml").exists()
    assert not (tmp_path / "evil").exists()
