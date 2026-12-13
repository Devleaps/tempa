"""Git tenants: a UI edit opens a pull request on the config repo (TEMPA-089). Off until configured; the
draft's change merged onto the config branch's head and pushed as a new branch, never the config branch; the
pull request opened through the GitHub App, else the host's page to open it; audited; the same through MCP.

The repo is a local bare repository reached through `file://` (tests/test_git_source.py).
"""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog
from tempa_api.routes.config import Clients, get_clients
from tempa_api.services import source_switch
from tempa_api.services.tenant_settings import SettingsPatch
from tests.test_git_source import ACME_OWNER, Remote, git, git_source, set_source
from tests.test_git_source import acme_owner as acme_owner  # noqa: F401 (two tenants, acme's owner)
from tests.test_git_source import allow_file as allow_file  # noqa: F401
from tests.test_git_source import remote as remote  # noqa: F401
from tests.test_github_app import KEY as APP_KEY
from tests.test_github_app import FakeApp
from tests.test_mcp_server import call
from tests.test_tenant_isolation import SIDES

ACME_TOKEN = SIDES["acme"].token("owner", ["grp-platform-owners"])
EXTRA = "standards/extra.md"
CONTENT = "---\ndescription: Extra\n---\n\n# Extra\n"


@pytest.fixture
def acme_repo(db: Session, remote: Remote, allow_file: None, acme_owner: None) -> Remote:  # noqa: F811
    """acme a Git tenant on its (public) config repo, with pull requests from Tempa turned on."""
    source = git_source(remote.url, auth={"type": "none"})
    set_source(db, "acme", source, config_mode="git", config_pull_requests={"enabled": True})
    return remote


def draft_with(client: TestClient, path: str = EXTRA, content: str = CONTENT) -> dict[str, Any]:
    draft = client.post("/v1/config/drafts", json={"title": "Add the extra standard"}, headers=ACME_OWNER)
    assert draft.status_code == 201, draft.text
    body = {"path": path, "content": content}
    changed = client.put(f"/v1/config/drafts/{draft.json()['id']}/file", json=body, headers=ACME_OWNER)
    assert changed.status_code == 200, changed.text
    return dict(changed.json())


def open_pr(client: TestClient, draft: str, **body: Any) -> Any:
    return client.post(f"/v1/config/drafts/{draft}/pull-request", json=body, headers=ACME_OWNER)


def bare(remote: Remote, *args: str) -> str:
    return git("--git-dir", str(remote.bare), *args, cwd=remote.work)


def test_a_draft_becomes_a_branch_with_its_change_on_the_config_branch(
    client: TestClient, acme_repo: Remote, db: Session
) -> None:
    main = git("rev-parse", "HEAD", cwd=acme_repo.work)
    draft = draft_with(client)
    assert draft["pull_requests"] is True and draft["pull_request"] is None
    assert draft["publish"]["action"] == "pull_request"
    opened = open_pr(client, draft["id"], revision=draft["revision"])
    assert opened.status_code == 200, opened.text
    pr = opened.json()["pull_request"]
    assert opened.json()["opened"] is True
    assert pr["branch"] == f"tempa/draft-{draft['id'][:8]}-r{draft['revision']}"
    assert pr["url"] is None and pr["compare_url"] is None  # file://: no host page, no GitHub App
    assert bare(acme_repo, "rev-parse", f"refs/heads/{pr['branch']}") == pr["sha"]
    assert bare(acme_repo, "rev-parse", "refs/heads/main") == main  # never the config branch
    assert bare(acme_repo, "rev-parse", f"{pr['sha']}^") == main
    assert bare(acme_repo, "show", f"{pr['sha']}:config/{EXTRA}") == CONTENT.strip()
    assert "Add the extra standard" in bare(acme_repo, "log", "-1", "--format=%s", pr["sha"])
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "config.pull_request")).all()
    assert entry.target == draft["id"] and entry.details["branch"] == pr["branch"]
    # The draft shows it, and the same revision again answers the same pull request.
    assert (
        client.get(f"/v1/config/drafts/{draft['id']}", headers=ACME_OWNER).json()["pull_request"]["sha"]
        == pr["sha"]
    )
    again = open_pr(client, draft["id"])
    assert again.status_code == 200 and again.json()["opened"] is False
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "config.pull_request")).all()) == 1


def test_the_change_is_merged_onto_a_head_that_moved(client: TestClient, acme_repo: Remote) -> None:
    draft = draft_with(client)
    newer = acme_repo.commit({"README.md": "# acme, newer\n"})
    pr = open_pr(client, draft["id"]).json()["pull_request"]
    assert bare(acme_repo, "rev-parse", f"{pr['sha']}^") == newer
    assert bare(acme_repo, "show", f"{pr['sha']}:README.md") == "# acme, newer"


def test_a_conflict_with_the_head_is_refused(client: TestClient, acme_repo: Remote) -> None:
    draft = draft_with(client)
    acme_repo.commit({f"config/{EXTRA}": "# Someone else's extra\n"})
    refused = open_pr(client, draft["id"])
    assert refused.status_code == 409 and refused.json()["action"] == "resolve"
    assert refused.json()["conflicts"][0]["path"] == EXTRA


def test_off_until_configured(client: TestClient, acme_repo: Remote, db: Session) -> None:
    set_source(db, "acme", git_source(acme_repo.url, auth={"type": "none"}), config_pull_requests=None)
    draft = draft_with(client)
    assert draft["pull_requests"] is False
    refused = open_pr(client, draft["id"])
    assert refused.status_code == 409 and refused.json()["action"] == "configure"


def test_managed_tenants_publish_instead(client: TestClient, acme_repo: Remote, db: Session) -> None:
    set_source(db, "acme", git_source(acme_repo.url, auth={"type": "none"}), config_mode="managed")
    refused = open_pr(client, draft_with(client)["id"])
    assert refused.status_code == 409 and refused.json()["action"] == "publish"


def test_an_invalid_or_stale_draft_is_refused(client: TestClient, acme_repo: Remote) -> None:
    broken = draft_with(client, "tenant.yaml", "id: acme\n")
    assert open_pr(client, broken["id"]).json()["action"] == "fix"
    draft = draft_with(client)
    stale = open_pr(client, draft["id"], revision=draft["revision"] - 1)
    assert stale.status_code == 409 and stale.json()["action"] == "reload"


def test_only_publishers_open_pull_requests(client: TestClient, acme_repo: Remote) -> None:
    lead = {"Authorization": f"Bearer {SIDES['acme'].token('lead', ['grp-platform-leads'])}"}
    draft = draft_with(client)
    assert (
        client.post(f"/v1/config/drafts/{draft['id']}/pull-request", json={}, headers=lead).status_code == 403
    )


def test_the_setting_is_validated() -> None:
    assert SettingsPatch.model_validate({"config_pull_requests": {"enabled": True}}).config_pull_requests
    for bad in ({"enabled": "yes"}, {"branch_prefix": "main"}, {"branch_prefix": "../x/"}, {"other": 1}):
        with pytest.raises(ValueError):
            SettingsPatch.model_validate({"config_pull_requests": bad})


# --- the GitHub App opens the pull request -----------------------------------------------------------------


class FakePulls:
    def __init__(self) -> None:
        self.opened: list[tuple[str, str, str, str, str]] = []
        self.tokens: list[str] = []

    def client(self, token: str) -> "FakePulls":
        self.tokens.append(token)
        return self

    def open_pull(self, repo: str, head: str, base: str, title: str, body: str) -> tuple[int, str]:
        self.opened.append((repo, head, base, title, body))
        return 12, f"https://github.com/{repo}/pull/12"


def test_with_the_github_app_the_pull_request_is_opened_on_github(
    client: TestClient,
    app: FastAPI,
    settings: Settings,
    db: Session,
    remote: Remote,  # noqa: F811
    allow_file: None,  # noqa: F811
    acme_owner: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.token_secret = settings.token_secret or "test-token-secret-0123456789abcdef-xyz"
    settings.github_app_id = "12345"
    settings.github_app_slug = "tempa-test"
    settings.github_app_private_key = SecretStr(APP_KEY)
    settings.github_app_webhook_secret = SecretStr("app-webhook-secret-for-tests")
    fake_app, pulls = FakeApp(), FakePulls()
    app.dependency_overrides[get_clients] = lambda: Clients(app_api=lambda s: fake_app, pulls=pulls.client)
    source = {"kind": "github", "repo": "acme/tempa-config", "credentials": "github_app"}
    set_source(
        db,
        "acme",
        source,
        config_mode="git",
        config_pull_requests={"enabled": True},
        github_app={"installation_id": 77, "account": "acme-org"},
    )
    # The repo is read and pushed over git: here the local repository stands in for GitHub's.
    monkeypatch.setattr(source_switch, "repo_url", lambda _source: remote.url)
    monkeypatch.setattr(source_switch, "repo_path", lambda _source: "config")
    draft = draft_with(client)
    opened = open_pr(client, draft["id"], title="Extra standard")
    assert opened.status_code == 200, opened.text
    pr = opened.json()["pull_request"]
    assert (pr["number"], pr["url"]) == (12, "https://github.com/acme/tempa-config/pull/12")
    [(repo, head, base, title, body)] = pulls.opened
    assert (repo, head, base, title) == ("acme/tempa-config", pr["branch"], "main", "Extra standard")
    assert "owner@acme.example" in body
    assert pulls.tokens == ["app-installation-token-77"]


def test_mcp_opens_the_pull_request(client: TestClient, acme_repo: Remote) -> None:
    draft = draft_with(client)
    ok, body = call(client, ACME_TOKEN, "open_draft_pull_request", draft_id=draft["id"])
    assert ok, body
    assert body["pull_request"]["branch"].startswith("tempa/draft-")
