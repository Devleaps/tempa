"""Push webhooks per Git source, "sync now" and the sync history (TEMPA-081).

acme has a git source on a local bare repository (tests/test_git_source.py's fixtures) and a webhook secret.
Background tasks run when the TestClient's request returns, so a sync a webhook starts is done by the next
line.
"""

import base64
import hashlib
import hmac
import json
import os
import shutil
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigSyncRun, TenantSecret
from tempa_api.db.rls import bind_tenant
from tempa_api.routes import config as config_routes
from tempa_api.routes.config import catch_up_once
from tempa_api.services import push_events, sync_history
from tests import test_mcp_server as mcp
from tests.test_git_source import (
    ACME_OWNER,
    DEVLEAPS_OWNER,
    LEAD,
    WEBHOOK_SECRET,
    Remote,
    git,
    git_versions,
    store_secret,
)
from tests.test_git_source import acme_git as acme_git  # noqa: F401 (fixtures)
from tests.test_git_source import acme_owner as acme_owner  # noqa: F401
from tests.test_git_source import allow_file as allow_file  # noqa: F401
from tests.test_git_source import hooked as hooked  # noqa: F401
from tests.test_git_source import remote as remote  # noqa: F401

URL = "/v1/config/source/webhook/acme"
WRONG = "not the secret"  # a wrong webhook secret, low-entropy so secret scanners stay quiet


def github(
    body: bytes, delivery: str = "d-1", event: str = "push", secret: str = WEBHOOK_SECRET
) -> dict[str, str]:
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": signature,
        "Content-Type": "application/json",
    }


def push(ref: str = "refs/heads/main", after: str = "a" * 40) -> bytes:
    return json.dumps({"ref": ref, "after": after}).encode()


def runs(db: Session, tenant: str = "acme") -> list[ConfigSyncRun]:
    db.expire_all()
    return list(
        db.scalars(
            select(ConfigSyncRun).where(ConfigSyncRun.tenant_id == tenant).order_by(ConfigSyncRun.created_at)
        )
    )


# --- what a delivery says (pure) ---------------------------------------------------------------------------


def test_each_host_is_read_from_its_own_headers_and_body() -> None:
    gh = push_events.parse({"x-github-event": "push", "x-github-delivery": "g1"}, {"ref": "refs/heads/main"})
    assert (gh.sender, gh.kind, gh.delivery_id, gh.refs) == ("github", "push", "g1", ("refs/heads/main",))
    gl = push_events.parse(
        {"x-gitlab-event": "Push Hook", "x-gitlab-event-uuid": "l1"}, {"ref": "refs/heads/dev"}
    )
    assert (gl.sender, gl.kind, gl.delivery_id, gl.refs) == ("gitlab", "push", "l1", ("refs/heads/dev",))
    changes = {"push": {"changes": [{"new": {"type": "branch", "name": "main"}}, {"new": None}]}}
    bb = push_events.parse({"x-event-key": "repo:push", "x-request-uuid": "b1"}, changes)
    assert (bb.sender, bb.kind, bb.delivery_id, bb.refs) == ("bitbucket", "push", "b1", ("refs/heads/main",))
    azure = {
        "publisherId": "tfs",
        "eventType": "git.push",
        "id": "z1",
        "resource": {"refUpdates": [{"name": "refs/heads/main", "newObjectId": "f" * 40}]},
    }
    az = push_events.parse({}, azure)
    assert (az.sender, az.kind, az.delivery_id, az.refs) == ("azure", "push", "z1", ("refs/heads/main",))
    other = push_events.parse({"x-tempa-delivery": "t1"}, {})
    assert (other.sender, other.kind, other.delivery_id, other.refs) == ("git", "push", "t1", None)


def test_events_other_than_a_push_and_deleted_branches() -> None:
    assert push_events.parse({"x-github-event": "ping"}, {}).kind == "ping"
    assert push_events.parse({"x-gitlab-event": "Merge Request Hook"}, {}).kind == "other"
    assert push_events.parse({"x-event-key": "pullrequest:created"}, {}).kind == "other"
    deleted = push_events.parse({"x-github-event": "push"}, {"ref": "refs/heads/main", "after": "0" * 40})
    assert deleted.refs == () and not push_events.matches(deleted, {"main"})


def test_only_the_configured_branch_matches() -> None:
    event = push_events.parse({"x-github-event": "push"}, {"ref": "refs/heads/feature"})
    assert not push_events.matches(event, {"main"})
    assert push_events.matches(event, {"main", "feature"})
    assert push_events.matches(push_events.parse({}, {}), {"main"})  # no refs named: the sync decides
    tag = push_events.parse({"x-gitlab-event": "Push Hook"}, {"ref": "refs/tags/main"})
    assert not push_events.matches(tag, {"main"})


# --- the webhook -------------------------------------------------------------------------------------------


def test_a_signed_github_push_syncs_once_per_delivery(
    client: TestClient, hooked: Remote, db: Session
) -> None:
    body = push()
    response = client.post(URL, content=body, headers=github(body))
    assert response.status_code == 202 and response.json() == {"status": "accepted"}
    head = git("rev-parse", "HEAD", cwd=hooked.work)
    assert git_versions(db) == [(head, "live")]
    [run] = runs(db)
    assert (run.trigger, run.sender, run.delivery_id, run.ref, run.outcome) == (
        "webhook",
        "github",
        "d-1",
        "refs/heads/main",
        "ingested",
    )
    assert run.version == head and run.status == "live" and run.finished_at is not None
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and (entry.actor, entry.channel) == ("webhook:github", "webhook")

    # A redelivery (GitHub's "Redeliver", a retry after a timeout) syncs nothing.
    hooked.commit({"README.md": "# changed\n"})
    again = client.post(URL, content=body, headers=github(body))
    assert again.status_code == 202 and again.json() == {"status": "duplicate", "delivery": "d-1"}
    assert len(git_versions(db)) == 1 and len(runs(db)) == 1
    # A new delivery does.
    fresh = client.post(URL, content=body, headers=github(body, delivery="d-2"))
    assert fresh.json() == {"status": "accepted"}
    assert len(git_versions(db)) == 2


@pytest.mark.parametrize(
    ("headers", "payload", "sender"),
    [
        (
            {"X-Gitlab-Token": WEBHOOK_SECRET, "X-Gitlab-Event": "Push Hook", "X-Gitlab-Event-UUID": "l-1"},
            {"object_kind": "push", "ref": "refs/heads/release"},
            "gitlab",
        ),
        (
            {"X-Event-Key": "repo:push", "X-Request-UUID": "b-1"},
            {"push": {"changes": [{"new": {"type": "branch", "name": "release"}}]}},
            "bitbucket",
        ),
        (
            {"Authorization": "Basic " + base64.b64encode(f"tempa:{WEBHOOK_SECRET}".encode()).decode()},
            {
                "publisherId": "tfs",
                "eventType": "git.push",
                "id": "z-1",
                "resource": {"refUpdates": [{"name": "refs/heads/release", "newObjectId": "f" * 40}]},
            },
            "azure",
        ),
    ],
)
def test_a_push_to_another_branch_is_ignored_and_one_to_the_branch_syncs(
    client: TestClient,
    hooked: Remote,
    db: Session,
    headers: dict[str, str],
    payload: dict[str, Any],
    sender: str,
) -> None:
    def deliver(data: dict[str, Any], delivery_headers: dict[str, str]) -> Any:
        body = json.dumps(data).encode()
        extra = {}
        if sender == "bitbucket":  # Bitbucket signs the body with the secret
            extra = {
                "X-Hub-Signature": "sha256="
                + hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
            }
        return client.post(URL, content=body, headers=delivery_headers | extra)

    ignored = deliver(payload, headers)
    assert ignored.status_code == 202, ignored.text
    assert ignored.json() == {"status": "ignored", "reason": "ref refs/heads/release"}
    assert git_versions(db) == []
    [run] = runs(db)
    assert (run.sender, run.outcome, run.ref) == (sender, "ignored", "refs/heads/release")

    to_main = json.loads(json.dumps(payload).replace("release", "main").replace("-1", "-2"))
    accepted = deliver(to_main, {k: v.replace("-1", "-2") for k, v in headers.items()})
    assert accepted.json() == {"status": "accepted"}
    assert len(git_versions(db)) == 1
    assert [r.outcome for r in runs(db)] == ["ignored", "ingested"]


def test_pings_other_events_and_deleted_branches_sync_nothing(
    client: TestClient, hooked: Remote, db: Session
) -> None:
    ping = b'{"zen": "Keep it logically awesome."}'
    assert client.post(URL, content=ping, headers=github(ping, event="ping")).json() == {"status": "pong"}
    pr = b'{"action": "opened"}'
    answer = client.post(URL, content=pr, headers=github(pr, event="pull_request", delivery="d-pr")).json()
    assert answer == {"status": "ignored", "reason": "event pull_request"}
    deleted = push(after="0" * 40)
    answer = client.post(URL, content=deleted, headers=github(deleted, delivery="d-del")).json()
    assert answer == {"status": "ignored", "reason": "ref (a deleted branch)"}
    assert git_versions(db) == []


@pytest.mark.parametrize(
    "headers",
    [
        {"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=" + "0" * 64},
        {"X-GitHub-Event": "push"},
        {"X-Gitlab-Token": WRONG, "X-Gitlab-Event": "Push Hook"},
    ],
)
def test_a_bad_signature_is_a_bare_401_and_records_nothing(
    client: TestClient, hooked: Remote, db: Session, headers: dict[str, str]
) -> None:
    response = client.post(URL, content=push(), headers=headers)
    assert response.status_code == 401 and response.json() == {"detail": "Unauthorized"}
    assert git_versions(db) == [] and runs(db) == []
    # The same for a tenant that does not exist or has no secret: nothing tells them apart.
    for tenant in ("nobody", "devleaps"):
        other = client.post(f"/v1/config/source/webhook/{tenant}", content=push(), headers=github(push()))
        assert other.status_code == 401 and other.json() == {"detail": "Unauthorized"}


def test_the_signature_covers_the_exact_body(client: TestClient, hooked: Remote, db: Session) -> None:
    signed = github(push())
    response = client.post(URL, content=push(ref="refs/heads/main "), headers=signed)
    assert response.status_code == 401


def test_webhooks_are_rate_limited_per_tenant(
    client: TestClient, hooked: Remote, db: Session, settings: Settings
) -> None:
    settings.limit_config_webhook_per_minute = 1
    wrong = {"X-Gitlab-Token": WRONG, "X-Gitlab-Event": "Push Hook"}
    for _ in range(3):  # unverified deliveries never spend the tenant's bucket (TEMPA-231)
        assert client.post(URL, content=push(), headers=wrong).status_code == 401
    body = push()
    assert client.post(URL, content=body, headers=github(body)).status_code == 202
    limited = client.post(URL, content=body, headers=github(body, delivery="d-3"))
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1
    assert len(runs(db)) == 1
    # Another tenant's bucket is its own.
    assert (
        client.post("/v1/config/source/webhook/devleaps", content=body, headers=github(body)).status_code
        == 401
    )


def test_webhooks_are_limited_per_address_before_any_work(
    client: TestClient, hooked: Remote, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEMPA-231: the per-address bucket is counted before a tenant is looked up or a secret decrypted."""
    settings.limit_webhook_ip_per_minute = 2
    looked_up: list[str] = []
    real = config_routes._tenant_webhook

    def counted(s: Settings, tenant: str) -> Any:
        looked_up.append(tenant)
        return real(s, tenant)

    monkeypatch.setattr(config_routes, "_tenant_webhook", counted)
    body = push()
    codes = [
        client.post("/v1/config/source/webhook/nobody", content=body, headers=github(body)).status_code
        for _ in range(3)
    ]
    assert codes == [401, 401, 429] and looked_up == ["nobody", "nobody"]
    assert client.post("/v1/config/webhook", content=body, headers=github(body)).status_code == 429
    app_hook = client.post("/v1/config/github-app/webhook", content=body, headers=github(body))
    assert app_hook.status_code in (429, 503)  # 503: the app is not configured here; never past the limit


def test_the_secrets_use_is_recorded_only_after_a_delivery_verified(
    client: TestClient, hooked: Remote, db: Session
) -> None:
    secret = stored_secret(db)
    assert secret.last_used_at is None
    wrong = {"X-Gitlab-Token": WRONG, "X-Gitlab-Event": "Push Hook"}
    assert client.post(URL, content=push(), headers=wrong).status_code == 401
    assert stored_secret(db).last_used_at is None
    body = push()
    assert client.post(URL, content=body, headers=github(body)).status_code == 202
    assert stored_secret(db).last_used_at is not None


def test_the_installation_webhook_answers_401_for_every_refusal(
    client: TestClient, hooked: Remote, settings: Settings
) -> None:
    """Without the installation's own secret it was 503 for a repo no tenant has and 401 for one a tenant
    has: an oracle for which repos are config sources (TEMPA-231)."""
    settings.github_webhook_secret = None
    unknown = json.dumps({"ref": "refs/heads/main", "repository": {"full_name": "nobody/nothing"}}).encode()
    response = client.post("/v1/config/webhook", content=unknown, headers=github(unknown))
    assert response.status_code == 401 and response.json() == {"detail": "Unauthorized"}


def stored_secret(db: Session) -> TenantSecret:
    db.expire_all()
    row = db.scalar(
        select(TenantSecret).where(TenantSecret.tenant_id == "acme", TenantSecret.name == "webhook_secret")
    )
    assert row is not None
    return row


def test_the_older_path_is_an_alias(client: TestClient, hooked: Remote, db: Session) -> None:
    body = push()
    response = client.post("/v1/config/webhook/git/acme", content=body, headers=github(body))
    assert response.json() == {"status": "accepted"}
    assert [r.delivery_id for r in runs(db)] == ["d-1"]


# --- sync now and the history ------------------------------------------------------------------------------


def test_sync_now_and_the_history(
    client: TestClient, acme_owner: None, hooked: Remote, db: Session, settings: Settings
) -> None:
    synced = client.post("/v1/config/sync", headers=ACME_OWNER)
    assert synced.status_code == 202, synced.text
    run_id = synced.json()["run"]
    history = client.get("/v1/config/source/syncs", headers=ACME_OWNER)
    assert history.status_code == 200, history.text
    [run] = history.json()["syncs"]
    assert run["id"] == run_id and run["trigger"] == "manual" and run["actor"] == "owner@acme.example"
    assert run["outcome"] == "ingested" and run["status"] == "live" and run["error"] is None

    # A catch-up poll that finds nothing new is not kept; one that publishes or fails is.
    catch_up_once(settings, "acme")
    assert len(runs(db)) == 1
    hooked.commit({"README.md": "# changed\n"})
    catch_up_once(settings, "acme")
    assert [r.trigger for r in runs(db)] == ["manual", "catch_up"]
    hooked.commit({"config/tenant.yaml": None})  # a broken commit: invalid, the live version stays
    catch_up_once(settings, "acme")
    latest = client.get("/v1/config/source/syncs", params={"limit": 1}, headers=ACME_OWNER).json()["syncs"]
    assert len(latest) == 1 and latest[0]["trigger"] == "catch_up"
    assert latest[0]["outcome"] in ("ingested", "error")

    owner = ACME_OWNER["Authorization"].removeprefix("Bearer ")
    ok, body = mcp.call(client, owner, "list_config_syncs", limit=5)
    assert ok and len(body["syncs"]) == 3
    assert client.get("/v1/config/source/syncs", headers=LEAD).status_code == 403
    assert client.get("/v1/config/source/syncs", params={"limit": 0}, headers=ACME_OWNER).status_code == 422


def test_a_failed_sync_shows_its_error(client: TestClient, acme_owner: None, hooked: Remote) -> None:
    shutil.rmtree(hooked.bare)  # the repository is gone
    assert client.post("/v1/config/sync", headers=ACME_OWNER).status_code == 202
    [run] = client.get("/v1/config/source/syncs", headers=ACME_OWNER).json()["syncs"]
    assert run["outcome"] == "error" and run["error"].startswith("GitError")
    assert WEBHOOK_SECRET not in run["error"]


def test_the_history_is_the_tenants_own(
    client: TestClient, acme_owner: None, hooked: Remote, db: Session, owner_engine: Engine
) -> None:
    body = push()
    client.post(URL, content=body, headers=github(body))
    assert len(runs(db)) == 1
    assert client.get("/v1/config/source/syncs", headers=DEVLEAPS_OWNER).json() == {"syncs": []}
    # Row-level security: a session bound to devleaps sees none of acme's runs, and the same delivery id is
    # another tenant's own.
    with Session(owner_engine) as plain:
        bind_tenant(plain, "devleaps")
        assert plain.scalars(select(ConfigSyncRun)).all() == []
        assert sync_history.start(plain, "devleaps", "webhook", actor="x", delivery_id="d-1") is not None
        plain.commit()
    assert {(r.tenant_id, r.delivery_id) for r in [*runs(db), *runs(db, "devleaps")]} == {
        ("acme", "d-1"),
        ("devleaps", "d-1"),
    }


def test_history_is_capped_per_tenant(db: Session, hooked: Remote, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_history, "KEEP", 3)
    started = []
    for _ in range(6):  # one transaction each: each its own now()
        started.append(sync_history.start(db, "acme", "manual", actor="x"))
        db.commit()
    kept = runs(db)
    assert len(kept) == 4 and [r.id for r in kept] == started[-4:]


# --- the webhook secret ------------------------------------------------------------------------------------


def test_the_webhook_secret_is_generated_and_shown_once(
    client: TestClient, acme_owner: None, acme_git: Remote, db: Session, settings: Settings
) -> None:
    settings.secrets_kek = SecretStr(base64.b64encode(os.urandom(32)).decode())
    generated = client.post("/v1/tenant/secrets/webhook_secret/generate", headers=ACME_OWNER)
    assert generated.status_code == 200, generated.text
    assert generated.headers["Cache-Control"] == "no-store"
    secret = generated.json()["value"]
    assert len(secret) >= 32 and generated.json()["secret"]["name"] == "webhook_secret"
    listed = client.get("/v1/tenant/secrets", headers=ACME_OWNER)
    assert secret not in listed.text
    source = client.get("/v1/config/source", headers=ACME_OWNER).json()
    assert source["webhook"]["secret_present"] is True and secret not in json.dumps(source)
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "secret.generate"))
    assert entry is not None and secret not in json.dumps(entry.details)
    body = push()
    assert client.post(URL, content=body, headers=github(body, secret=secret)).json() == {
        "status": "accepted"
    }
    # Generating again replaces it: the old one no longer verifies.
    client.post("/v1/tenant/secrets/webhook_secret/generate", headers=ACME_OWNER)
    stale = client.post(URL, content=body, headers=github(body, secret=secret, delivery="d-9"))
    assert stale.status_code == 401
    assert client.post("/v1/tenant/secrets/webhook_secret/generate", headers=LEAD).status_code == 403


def test_mcp_never_generates_the_webhook_secret(
    client: TestClient, acme_owner: None, settings: Settings
) -> None:
    settings.secrets_kek = SecretStr(base64.b64encode(os.urandom(32)).decode())
    owner = ACME_OWNER["Authorization"].removeprefix("Bearer ")
    ok, text = mcp.call(client, owner, "generate_deploy_key", name="webhook_secret")
    assert not ok and "tempa-web" in text


def test_the_source_says_how_to_set_up_the_webhook(
    client: TestClient, acme_owner: None, acme_git: Remote, db: Session, settings: Settings
) -> None:
    store_secret(db, settings, "acme", "webhook_secret", WEBHOOK_SECRET)
    webhook = client.get("/v1/config/source", headers=ACME_OWNER).json()["webhook"]
    assert webhook["url"] == "https://tempa.test/v1/config/source/webhook/acme"
    assert webhook["branches"] == ["main"]
    assert set(webhook["setup"]) == {"github", "gitlab", "bitbucket", "azure"}
