"""Switching the source of truth (TEMPA-090): export a managed tenant to its Git repo (a download, or a branch
pushed with the source's credentials), import the repo into managed mode, and switch `config_mode`, each with
a dry-run diff first; audited, and the same through MCP.

Like tests/test_git_source.py, the repo is a local bare repository reached through `file://`.
"""

import io
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, ConfigVersion, Tenant
from tempa_api.services import source_switch
from tempa_api.services.source_switch import SwitchError
from tempa_api.services.tenant_settings import ConfigSourceSettings, GitSourceSettings
from tests.auth_helpers import auth
from tests.test_git_source import ACME_OWNER, Remote, git, git_source, set_source
from tests.test_git_source import acme_owner as acme_owner  # noqa: F401 (two tenants, acme's owner)
from tests.test_git_source import allow_file as allow_file  # noqa: F401
from tests.test_git_source import remote as remote  # noqa: F401
from tests.test_mcp_server import call
from tests.test_tenant_isolation import SIDES

ACME_TOKEN = SIDES["acme"].token("owner", ["grp-platform-owners"])
ACME_LEAD = auth(SIDES["acme"].token("lead", ["grp-platform-leads"]))
EXTRA = "standards/extra.md"


@pytest.fixture
def acme_repo(db: Session, remote: Remote, allow_file: None, acme_owner: None) -> Remote:  # noqa: F811
    """acme managed by Tempa, with its config repo as a (public) git source: config/ holds what is live."""
    set_source(db, "acme", git_source(remote.url, auth={"type": "none"}), config_mode="managed")
    return remote


def managed_change(client: TestClient) -> None:
    """A draft published in Tempa: live now differs from the repo by one standard."""
    draft = client.post("/v1/config/drafts", json={"title": "Extra"}, headers=ACME_OWNER).json()
    body = {"path": EXTRA, "content": "---\ndescription: Extra\n---\n\n# Extra\n"}
    assert (
        client.put(f"/v1/config/drafts/{draft['id']}/file", json=body, headers=ACME_OWNER).status_code == 200
    )
    assert (
        client.post(f"/v1/config/drafts/{draft['id']}/publish", json={}, headers=ACME_OWNER).status_code
        == 200
    )


def push(client: TestClient, **body: Any) -> Any:
    return client.post("/v1/config/export/push", json=body, headers=ACME_OWNER)


def actions(db: Session, action: str) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action)))


# --- pure ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:acme/cfg.git", "https://github.com/acme/cfg/compare/main...tempa/x?expand=1"),
        (
            "git@gitlab.com:acme/team/cfg.git",
            "https://gitlab.com/acme/team/cfg/-/merge_requests/new?merge_request%5Bsource_branch%5D=tempa/x"
            "&merge_request%5Btarget_branch%5D=main",
        ),
        (
            "git@bitbucket.org:acme/cfg.git",
            "https://bitbucket.org/acme/cfg/pull-requests/new?source=tempa/x&dest=main",
        ),
        (
            "git@ssh.dev.azure.com:v3/acme/proj/cfg",
            "https://dev.azure.com/acme/proj/_git/cfg/pullrequestcreate?sourceRef=tempa/x&targetRef=main",
        ),
        (
            "https://dev.azure.com/acme/proj/_git/cfg",
            "https://dev.azure.com/acme/proj/_git/cfg/pullrequestcreate?sourceRef=tempa/x&targetRef=main",
        ),
        ("ssh://git@git.example.com:2222/team/cfg.git", None),
    ],
)
def test_the_page_that_opens_a_pull_request(url: str, expected: str | None) -> None:
    auth = {"type": "none" if url.startswith("https") else "ssh_key"}
    source = GitSourceSettings.model_validate({"kind": "git", "url": url, "auth": auth})
    assert source_switch.compare_url(source, "tempa/x", "main") == expected


def test_a_github_source_is_read_over_https() -> None:
    source = ConfigSourceSettings(repo="acme/cfg")
    assert source_switch.repo_url(source) == "https://github.com/acme/cfg.git"
    assert source_switch.repo_path(source) == ""
    assert source_switch.compare_url(source, "tempa/x", "main") == (
        "https://github.com/acme/cfg/compare/main...tempa/x?expand=1"
    )
    with pytest.raises(SwitchError, match="overlay"):
        source_switch.refuse_overlay(ConfigSourceSettings(repo="acme/cfg", overlay_repo="acme/demo"))


@pytest.mark.parametrize("branch", ["main", "trunk", "../x", "a..b", "-x", "x.lock", "a//b", ""])
def test_tempa_never_pushes_to_the_config_or_default_branch(branch: str) -> None:
    with pytest.raises(SwitchError):
        source_switch.check_branch(branch, config_branch="main", default_branch="trunk")
    assert source_switch.check_branch("tempa/export-1", config_branch="main", default_branch="trunk")


# --- export -------------------------------------------------------------------------------------------------


def test_the_live_tree_downloads_as_a_zip_or_files(client: TestClient, acme_repo: Remote) -> None:
    response = client.get("/v1/config/export", headers=ACME_OWNER)
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
    assert "tenant.yaml" in names
    files = client.get("/v1/config/export", params={"format": "json"}, headers=ACME_OWNER).json()
    assert files["version"]["ref"] == "acme-1"
    assert {f["path"] for f in files["files"]} == set(names)


def test_export_diffs_first_then_pushes_a_branch(client: TestClient, acme_repo: Remote, db: Session) -> None:
    main_before = git("rev-parse", "HEAD", cwd=acme_repo.work)
    assert push(client).json()["summary"] == {"added": 0, "removed": 0, "changed": 0}
    managed_change(client)
    dry = push(client)
    assert dry.status_code == 200, dry.text
    body = dry.json()
    assert body["dry_run"] is True and body["summary"]["added"] == 1 and body["branch"] is None
    assert [f["path"] for f in body["files"]] == [EXTRA]
    assert not actions(db, "config.export")

    done = push(client, dry_run=False, branch="tempa/from-tempa")
    assert done.status_code == 200, done.text
    sha = done.json()["sha"]
    assert done.json()["branch"] == "tempa/from-tempa" and done.json()["compare_url"] is None  # file://
    bare = str(acme_repo.bare)
    assert git("--git-dir", bare, "rev-parse", "refs/heads/tempa/from-tempa", cwd=acme_repo.work) == sha
    assert git("--git-dir", bare, "rev-parse", "refs/heads/main", cwd=acme_repo.work) == main_before
    listing = git("--git-dir", bare, "ls-tree", "-r", "--name-only", sha, cwd=acme_repo.work).splitlines()
    assert f"config/{EXTRA}" in listing and "README.md" in listing  # the rest of the repo stays
    parent = git("--git-dir", bare, "rev-parse", f"{sha}^", cwd=acme_repo.work)
    assert parent == main_before
    author = git("--git-dir", bare, "log", "-1", "--format=%ae %cn", sha, cwd=acme_repo.work)
    assert author == "owner@acme.example Tempa"
    [entry] = actions(db, "config.export")
    assert entry.details["branch"] == "tempa/from-tempa" and entry.details["sha"] == sha

    again = push(client, dry_run=False, branch="tempa/from-tempa")
    assert again.status_code == 409 and "exists already" in again.json()["detail"]
    refused = push(client, dry_run=False, branch="main")
    assert refused.status_code == 422 and "never pushes to main" in refused.json()["detail"]


def test_export_needs_a_source_and_a_platform_owner(
    client: TestClient, acme_owner: None, db: Session
) -> None:  # noqa: F811
    response = push(client)
    assert response.status_code == 409 and response.json()["action"] == "source"
    lead = ACME_LEAD
    assert client.post("/v1/config/export/push", json={}, headers=lead).status_code == 403
    assert client.post("/v1/config/import", json={}, headers=lead).status_code == 403
    assert client.post("/v1/config/mode", json={"mode": "git"}, headers=lead).status_code == 403


# --- import -------------------------------------------------------------------------------------------------


def test_import_validates_diffs_and_then_makes_the_repo_managed(
    client: TestClient, acme_repo: Remote, db: Session
) -> None:
    set_source(db, "acme", git_source(acme_repo.url, auth={"type": "none"}), config_mode="git")
    head = acme_repo.commit({f"config/{EXTRA}": "---\ndescription: Extra\n---\n\n# Extra\n"})
    dry = client.post("/v1/config/import", json={}, headers=ACME_OWNER)
    assert dry.status_code == 200, dry.text
    body = dry.json()
    assert body["dry_run"] is True and body["valid"] is True and body["head"]["sha"] == head
    assert body["summary"]["added"] == 1 and body["semantic"]["assets"]["standard"]["added"] == ["extra"]

    done = client.post("/v1/config/import", json={"dry_run": False}, headers=ACME_OWNER)
    assert done.status_code == 200, done.text
    assert done.json()["mode"] == "managed" and done.json()["version"]["source"] == "import"
    db.expire_all()
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.platform_settings["config_mode"] == "managed"
    live = db.get(ConfigVersion, tenant.live_config_version_id)
    assert live is not None and (live.source, live.source_ref) == ("import", head)
    [entry] = actions(db, "config.import")
    assert entry.details["previous_mode"] == "git" and entry.details["sha"] == head


def test_an_invalid_head_is_not_imported(client: TestClient, acme_repo: Remote) -> None:
    acme_repo.commit({"config/tenant.yaml": "id: someone-else\nname: X\n"})
    dry = client.post("/v1/config/import", json={}, headers=ACME_OWNER)
    assert dry.status_code == 200 and dry.json()["valid"] is False
    refused = client.post("/v1/config/import", json={"dry_run": False}, headers=ACME_OWNER)
    assert refused.status_code == 422 and refused.json()["issues"]


# --- the mode -----------------------------------------------------------------------------------------------


def test_switching_to_git_is_refused_while_the_head_differs_from_live(
    client: TestClient, acme_repo: Remote, db: Session
) -> None:
    managed_change(client)
    dry = client.post("/v1/config/mode", json={"mode": "git"}, headers=ACME_OWNER)
    assert dry.status_code == 200, dry.text
    assert dry.json()["head_is_live"] is False and dry.json()["summary"]["removed"] == 1
    refused = client.post("/v1/config/mode", json={"mode": "git", "dry_run": False}, headers=ACME_OWNER)
    assert refused.status_code == 409 and refused.json()["action"] == "export"
    forced = client.post(
        "/v1/config/mode", json={"mode": "git", "dry_run": False, "force": True}, headers=ACME_OWNER
    )
    assert forced.status_code == 200, forced.text
    assert client.get("/v1/config/drafts", headers=ACME_OWNER).json()["mode"] == "git"
    [entry] = actions(db, "config.mode_change")
    assert entry.details == {
        "mode": "git",
        "previous_mode": "managed",
        "force": True,
        "head": git("rev-parse", "HEAD", cwd=acme_repo.work),
        "head_is_live": False,
    }
    back = client.post("/v1/config/mode", json={"mode": "managed", "dry_run": False}, headers=ACME_OWNER)
    assert back.status_code == 200 and back.json()["previous_mode"] == "git"


def test_switching_to_git_when_the_head_is_live(client: TestClient, acme_repo: Remote) -> None:
    dry = client.post("/v1/config/mode", json={"mode": "git"}, headers=ACME_OWNER)
    assert dry.json()["head_is_live"] is True
    done = client.post("/v1/config/mode", json={"mode": "git", "dry_run": False}, headers=ACME_OWNER)
    assert done.status_code == 200 and done.json()["mode"] == "git"


# --- MCP ----------------------------------------------------------------------------------------------------


def test_mcp_exports_imports_and_switches(client: TestClient, acme_repo: Remote, db: Session) -> None:
    ok, files = call(client, ACME_TOKEN, "get_config_export")
    assert ok and any(f["path"] == "tenant.yaml" for f in files["files"])
    managed_change(client)
    ok, dry = call(client, ACME_TOKEN, "export_config")
    assert ok and dry["summary"]["added"] == 1
    ok, done = call(client, ACME_TOKEN, "export_config", dry_run=False, branch="tempa/agent")
    assert ok and done["branch"] == "tempa/agent"
    ok, mode = call(client, ACME_TOKEN, "switch_config_mode", mode="git")
    assert ok and mode["dry_run"] is True and mode["head_is_live"] is False
    ok, imported = call(client, ACME_TOKEN, "import_config")
    assert ok and imported["dry_run"] is True
    assert {e.channel for e in actions(db, "config.export")} == {"mcp"}
