"""Testing a config source before saving it (TEMPA-272): `POST /v1/config/source/test`.

The test reads the branch head with the source's credentials and saves nothing: not the source, not a token
typed into the form, not an SSH host key seen for the first time. A failed test says why, so the form can say
what to fix. Nothing reaches a real Git host (`tests/test_git_source.py` has the local "server").
"""

import json
import subprocess
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Tenant, TenantSecret
from tempa_api.routes.config import Clients, failure_reason, get_clients
from tempa_api.services.git_client import BranchMissing, GitClient, GitError, HostKeyChanged
from tempa_api.services.git_url import GitUrlError
from tempa_api.services.sync_status import TRACKER
from tests import test_mcp_server as mcp
from tests.test_git_source import (
    ACME_OWNER,
    HOST_KEY,
    LEAD,
    OTHER_KEY,
    TOKEN,
    Recorder,
    Remote,
    git,
    git_source,
    git_versions,
    public_resolver,
    set_source,
    store_secret,
)
from tests.test_git_source import acme_owner as acme_owner  # noqa: F401 (the fixture)
from tests.test_git_source import allow_file as allow_file  # noqa: F401 (the fixture)
from tests.test_git_source import remote as remote  # noqa: F401 (the fixture)

SSH_URL = "git@gitlab.com:acme/tempa-config.git"


def platform(db: Session) -> dict[str, Any]:
    db.expire_all()
    row = db.get(Tenant, "acme")
    assert row is not None
    return dict(row.platform_settings or {})


def config_changes(db: Session) -> list[str]:
    """Audit entries about the config or the tenant's settings (a first sign-in records its roles)."""
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action.like("config.%")))
    return [*actions, *db.scalars(select(AuditLog.action).where(AuditLog.action.like("tenant.%")))]


def use(app: FastAPI, runner: Any) -> None:
    app.dependency_overrides[get_clients] = lambda: Clients(
        git=GitClient(runner=runner, resolver=public_resolver)
    )


def try_source(client: TestClient, source: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    response = client.post(
        "/v1/config/source/test", json={"config_source": dict(source)} | extra, headers=ACME_OWNER
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# --- why a test failed (pure) ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (GitUrlError("not a public address"), "url"),
        (HostKeyChanged("the SSH host key of gitlab.com is not the one Tempa pinned"), "host_key"),
        (BranchMissing("branch 'main' does not exist on gitlab.com"), "branch"),
        (
            GitError("reading the branch head of failed: git@1.2.3.4: Permission denied (publickey)."),
            "access",
        ),
        (GitError("reading the branch head of failed: fatal: Authentication failed for 'x'"), "access"),
        (GitError("reading the branch head of failed: remote: Repository not found."), "access"),
        (GitError("reading the branch head of gitlab.com: no answer within 60s"), "unreachable"),
    ],
)
def test_a_failed_test_says_what_to_fix(error: Exception, reason: str) -> None:
    assert failure_reason(error) == reason


# --- the API -----------------------------------------------------------------------------------------------


def test_a_managed_tenant_tests_connects_and_imports_its_repo(
    client: TestClient, acme_owner: None, db: Session, remote: Remote, allow_file: None, app: FastAPI
) -> None:
    """The whole chain as tempa-web runs it: test, connect (the tenant stays managed), take the head."""
    app.dependency_overrides[get_clients] = lambda: Clients()
    head = git("rev-parse", "HEAD", cwd=remote.work)
    before = platform(db)

    tested = try_source(client, git_source(remote.url))
    assert tested == {
        "ok": True,
        "branch": "main",
        "sha": head,
        "host_keys": [],
        "error": None,
        "reason": None,
    }
    assert platform(db) == before  # saved nothing

    saved = client.patch(
        "/v1/tenant/settings",
        json={"config_source": git_source(remote.url), "config_mode": "managed"},
        headers=ACME_OWNER,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["platform"]["config_mode"] == "managed"

    imported = client.post("/v1/config/import", json={"dry_run": False}, headers=ACME_OWNER)
    assert imported.status_code == 200, imported.text
    assert imported.json()["mode"] == "managed"
    assert imported.json()["head"]["sha"] == head


def test_a_missing_branch_fails_the_test_and_saves_nothing(
    client: TestClient, acme_owner: None, db: Session, remote: Remote, allow_file: None, app: FastAPI
) -> None:
    app.dependency_overrides[get_clients] = lambda: Clients()
    before = platform(db)
    body = try_source(client, git_source(remote.url, branch="production"))
    assert (body["ok"], body["reason"], body["sha"]) == (False, "branch", None)
    assert "branch 'production' does not exist" in body["error"]
    assert platform(db) == before and config_changes(db) == []
    assert git_versions(db) == []


def test_a_first_seen_host_key_is_shown_but_not_pinned(
    client: TestClient, acme_owner: None, db: Session, settings: Settings, remote: Remote, app: FastAPI
) -> None:
    store_secret(db, settings, "acme", "git_ssh_key")
    use(app, Recorder(remote.bare))
    body = try_source(client, git_source(SSH_URL, auth={"type": "ssh_key"}))
    assert body["ok"] is True and body["host_keys"] == [f"gitlab.com {HOST_KEY}"]
    assert "git_known_hosts" not in platform(db) and "config_source" not in platform(db)


def test_a_host_key_that_is_not_the_pinned_one_fails_the_test(
    client: TestClient, acme_owner: None, db: Session, settings: Settings, remote: Remote, app: FastAPI
) -> None:
    store_secret(db, settings, "acme", "git_ssh_key")
    set_source(
        db,
        "acme",
        git_source(SSH_URL, auth={"type": "ssh_key"}),
        git_known_hosts=[f"gitlab.com {HOST_KEY}"],
    )
    use(app, Recorder(remote.bare, host_key=OTHER_KEY))
    body = try_source(client, git_source(SSH_URL, auth={"type": "ssh_key"}))
    assert (body["ok"], body["reason"]) == (False, "host_key")
    assert "not the one Tempa pinned" in body["error"]
    assert platform(db)["git_known_hosts"] == [f"gitlab.com {HOST_KEY}"]


def refused_key(
    argv: Sequence[str], *, env: Mapping[str, str], cwd: str, stdin: bytes | None, timeout: float
) -> subprocess.CompletedProcess[bytes]:
    """A Git server that does not know the deploy key."""
    stderr = (
        b"git@140.82.121.3: Permission denied (publickey).\nfatal: Could not read from remote repository.\n"
    )
    return subprocess.CompletedProcess(list(argv), 128, b"", stderr)


def test_a_key_the_server_refuses_fails_the_test(
    client: TestClient, acme_owner: None, db: Session, settings: Settings, app: FastAPI
) -> None:
    store_secret(db, settings, "acme", "git_ssh_key")
    use(app, refused_key)
    body = try_source(client, git_source(SSH_URL, auth={"type": "ssh_key"}))
    assert (body["ok"], body["reason"]) == (False, "access")
    assert "Permission denied (publickey)" in body["error"]


def test_a_missing_deploy_key_fails_the_test_with_how_to_get_one(
    client: TestClient, acme_owner: None, remote: Remote, app: FastAPI
) -> None:
    use(app, Recorder(remote.bare))
    body = try_source(client, git_source(SSH_URL, auth={"type": "ssh_key"}))
    assert (body["ok"], body["reason"]) == (False, "credentials")
    assert "generate it" in body["error"]


def test_a_typed_token_is_used_once_and_never_stored_or_answered(
    client: TestClient, acme_owner: None, db: Session, remote: Remote, app: FastAPI
) -> None:
    recorder = Recorder(remote.bare)
    use(app, recorder)
    source = git_source("https://gitlab.com/acme/tempa-config.git", auth={"type": "https_token"})
    response = client.post(
        "/v1/config/source/test", json={"config_source": source, "token": TOKEN}, headers=ACME_OWNER
    )
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True and TOKEN not in response.text
    assert any("http.extraHeader" in env.values() for _, env in recorder.calls)  # git got it
    assert db.scalar(select(func.count()).select_from(TenantSecret)) == 0
    assert TOKEN not in json.dumps(platform(db))


def test_a_token_too_long_is_refused_without_echoing_it(client: TestClient, acme_owner: None) -> None:
    source = git_source("https://gitlab.com/acme/tempa-config.git", auth={"type": "https_token"})
    long = "t" * 9000
    response = client.post(
        "/v1/config/source/test", json={"config_source": source, "token": long}, headers=ACME_OWNER
    )
    assert response.status_code == 422 and long not in response.text


def test_only_platform_owners_of_the_tenant_test_a_source(client: TestClient, acme_owner: None) -> None:
    source = git_source(SSH_URL, auth={"type": "ssh_key"})
    response = client.post("/v1/config/source/test", json={"config_source": source}, headers=LEAD)
    assert response.status_code == 403


def test_a_url_tempa_must_not_reach_is_refused_before_anything_runs(
    client: TestClient, acme_owner: None
) -> None:
    response = client.post(
        "/v1/config/source/test",
        json={"config_source": git_source("https://127.0.0.1/acme/cfg.git")},
        headers=ACME_OWNER,
    )
    assert response.status_code == 422 and "not a public address" in response.text


def test_the_mcp_tool_tests_a_source(
    client: TestClient, acme_owner: None, remote: Remote, allow_file: None, app: FastAPI
) -> None:
    app.dependency_overrides[get_clients] = lambda: Clients()
    owner = ACME_OWNER["Authorization"].removeprefix("Bearer ")
    ok, body = mcp.call(client, owner, "test_config_source", config_source=git_source(remote.url))
    assert ok and body["ok"] is True and body["sha"] == git("rev-parse", "HEAD", cwd=remote.work)
    TRACKER.clear()
