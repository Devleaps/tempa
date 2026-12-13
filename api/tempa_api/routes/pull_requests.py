"""Git tenants: a draft becomes a pull request on the config repo (TEMPA-089).

`POST /v1/config/drafts/{id}/pull-request` (`config.publish` on the tenant node), for a tenant in `git` mode
that turned pull requests on (`config_pull_requests.enabled`; off by default, 409 `action: "configure"`):

1. The draft's change since its base is merged three ways onto the config branch's head (a file both changed
   differently is 409 `action: "resolve"`, as for a rebase).
2. The result is one commit on a new branch `<branch_prefix>draft-<id>-r<revision>`, pushed with the source's
   credentials (a deploy key with write access, a token, or the GitHub App's installation token). Never the
   config branch or the repo's default branch.
3. With the GitHub App the pull request is opened through GitHub's API; on any other host the answer has the
   host's page to open it (`compare_url`), or the branch alone for a host Tempa does not know.

The same revision again answers the pull request it already has. Audited `config.pull_request`. The pull
request's `tempa/config` check (TEMPA-080) validates it; merging it publishes it like any push.
"""

import logging
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import check
from tempa_api.auth.principal import Permission
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.config import Clients, ClientsDep, app_installation_token
from tempa_api.routes.drafts import Publisher, draft_json
from tempa_api.routes.source_switch import repo_head, stored_source
from tempa_api.services import drafts, pull_requests, source_switch, tenant_settings
from tempa_api.services.config_store import Bundle
from tempa_api.services.drafts import DraftError
from tempa_api.services.git_client import Commit
from tempa_api.services.source_switch import SwitchError
from tempa_api.services.sync_status import failure
from tempa_api.services.tenant_settings import ConfigSourceSettings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/config/drafts", tags=["config"])


class PullRequestRequest(BaseModel):
    revision: int | None = Field(default=None, description="the draft's revision the pull request is of")
    title: str | None = Field(
        default=None, max_length=pull_requests.MAX_TITLE, description="default the draft's"
    )


@router.post("/{draft_id}/pull-request")
def open_pull_request(
    draft_id: str,
    body: PullRequestRequest,
    principal: Publisher,
    session: SessionDep,
    settings: SettingsDep,
    clients: ClientsDep,
) -> dict[str, Any]:
    """Push the draft as a branch of the config repo and open its pull request (see the module docstring)."""
    tenant = principal.tenant_id
    check(principal, Permission.CONFIG_PUBLISH, (tenant,))
    draft = drafts.get(session, tenant, draft_id)
    if draft.status != "open":
        raise DraftError(409, f"the draft is {draft.status}")
    if body.revision is not None and body.revision != draft.revision:
        raise DraftError(409, "the draft changed: reload it", action="reload", revision=draft.revision)
    effective, source = stored_source(session, settings, tenant)
    if effective.config_mode != "git":
        raise DraftError(
            409, "this tenant's config is managed in Tempa: publish the draft instead", action="publish"
        )
    if not effective.pull_requests.enabled:
        raise DraftError(
            409,
            "pull requests from Tempa are off for this tenant: give the config source's credentials write "
            'access, then PATCH /v1/tenant/settings {"config_pull_requests": {"enabled": true}}',
            action="configure",
        )
    if not draft.valid:
        raise DraftError(422, "the draft has errors: fix them first", action="fix", issues=draft.issues)
    existing = pull_requests.latest(session, draft)
    if existing is not None and existing["revision"] == draft.revision:
        return draft_json(session, settings, draft) | {"pull_request": existing, "opened": False}

    branch_name = pull_requests.branch_name(effective.pull_requests.branch_prefix, draft)
    with repo_head(session, settings, clients, tenant, effective, source) as (git, fetched):
        head = fetched.bundle if isinstance(fetched.bundle, Bundle) else Bundle.of(())
        merged, conflicts = drafts.merge3(
            drafts.version_bundle(session, drafts.base_of(session, draft)),
            drafts.working_bundle(session, draft),
            head,
        )
        if conflicts:
            raise DraftError(
                409,
                f"{len(conflicts)} file(s) changed both in the draft and on {source.branch} since the "
                "draft's base: rebase the draft (after the next sync) and try again",
                action="resolve",
                conflicts=[c.json() for c in conflicts],
            )
        tree = Bundle.of(merged)
        files = drafts.file_diffs(head, tree)
        if not files:
            raise DraftError(409, f"the draft changes nothing on {source.branch}", action="none")
        branch = source_switch.check_branch(
            branch_name, config_branch=source.branch, default_branch=git.default_branch()
        )
        if git.branch_exists(branch):
            raise SwitchError(409, f"branch {branch} exists already in the config repo")
        summary = {s: sum(1 for f in files if f["status"] == s) for s in ("added", "removed", "changed")}
        title = pull_requests.title_of(draft, body.title)
        description = pull_requests.body_of(draft, principal.actor, summary)
        commit = Commit(
            branch, f"{title}\n\n{description}", principal.name or principal.actor, principal.actor
        )
        sha = git.push_tree(fetched, source_switch.repo_path(source), tree, commit)
    number, url, error = _open_on_github(
        session, settings, clients, tenant, source, branch, title, description
    )
    record = {
        "branch": branch,
        "sha": sha,
        "url": url,
        "number": number,
        "compare_url": None if url else source_switch.compare_url(source, branch, source.branch),
        "revision": draft.revision,
        "base": fetched.sha,
        "error": error,
    }
    audit.record(
        session,
        tenant_id=tenant,
        actor=principal.actor,
        action=audit.Action.CONFIG_PULL_REQUEST,
        target=str(draft.id),
        details=record | {"repo": source_switch.repo_url(source), "files": len(files)},
    )
    session.commit()
    return draft_json(session, settings, draft) | {
        "pull_request": pull_requests.latest(session, draft),
        "opened": True,
    }


def _open_on_github(
    session: Session,
    settings: Settings,
    clients: Clients,
    tenant: str,
    source: tenant_settings.AnySourceSettings,
    branch: str,
    title: str,
    description: str,
) -> tuple[int | None, str | None, str | None]:
    """The pull request opened through the tenant's GitHub App: (number, URL, None); without the app (None,
    None, None), and the answer has the page to open one. The branch is pushed either way, so a GitHub error
    is (None, None, the error) rather than a failure: the person opens the pull request by hand."""
    if not (isinstance(source, ConfigSourceSettings) and source.credentials == tenant_settings.GITHUB_APP):
        return None, None, None
    try:
        token = app_installation_token(session, settings, clients, tenant)
        number, url = clients.pulls(token).open_pull(source.repo, branch, source.branch, title, description)
    except Exception as exc:  # noqa: BLE001 - the branch is pushed; the person can still open it by hand
        log.warning("tenant %s: no pull request for %s (%s)", tenant, branch, failure(exc))
        return None, None, f"GitHub did not open the pull request: {failure(exc)}"
    return number, url, None
