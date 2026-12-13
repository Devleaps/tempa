"""The GitHub App (TEMPA-080, `services/github_app.py`), under `/v1/config/github-app`.

- `GET` (platform owner): whether the app is configured here, and the tenant's binding.
- `POST /install` (platform owner): the install URL with a signed `state` (CSRF).
- `POST /bind` `{installation_id, state}` (platform owner): bind the installation GitHub sent back.
- `DELETE` (platform owner): forget the binding.
- `POST /webhook` (GitHub, the app's webhook secret): a push syncs the tenant; a pull request to the config
  branch gets a commit status.

Every endpoint but `GET` answers 503 until the app is configured (`Settings.github_app_enabled`).
"""

import asyncio
import contextlib
import json
import logging
import tempfile
from pathlib import Path
from typing import Annotated, Any, NoReturn

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit, ratelimit
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Tenant
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.config import (
    Clients,
    ClientsDep,
    _ip_first,
    _session,
    _start_run,
    app_source,
    catch_up_once,
)
from tempa_api.services import config_store, drafts, github_app, push_events, tenant_settings
from tempa_api.services.github import ConfigSource
from tempa_api.services.github_app import AppError
from tempa_api.services.sync_status import failure
from tempa_api.services.tenant_settings import ConfigSourceSettings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/config/github-app", tags=["config"])

Owner = Annotated[Principal, Depends(require_any(Permission.TENANT_SETTINGS))]
PR_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})


def _owner(principal: Principal) -> None:
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))


def _enabled(settings: Settings) -> None:
    if not settings.github_app_enabled():
        raise HTTPException(503, "the GitHub App is not configured on this installation")


def _fail(exc: AppError) -> NoReturn:
    raise HTTPException(exc.status, exc.message) from None


@router.get("")
def app_state(principal: Owner, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """Whether the GitHub App is configured here (`enabled`; tempa-web hides it otherwise) and the tenant's
    binding: the installation id and the account it is installed on."""
    _owner(principal)
    platform = session.scalar(select(Tenant.platform_settings).where(Tenant.id == principal.tenant_id))
    return {
        "enabled": settings.github_app_enabled(),
        "app": settings.github_app_slug if settings.github_app_enabled() else None,
        "binding": github_app.binding_of(platform),
        "credentials": tenant_settings.GITHUB_APP,
    }


@router.post("/install")
def start_install(principal: Owner, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """The URL that installs the app on GitHub. Its `state` names this tenant and this person and expires in
    15 minutes: GitHub sends it back with the installation id, and only the same person binds it."""
    _owner(principal)
    _enabled(settings)
    state = github_app.make_state(settings, principal.tenant_id, principal.actor)
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.GITHUB_APP_INSTALL,
        target=settings.github_app_slug or "github-app",
        details={"expires_in_seconds": github_app.STATE_TTL_SECONDS},
    )
    session.commit()
    return {"url": github_app.install_url(settings, state), "state": state}


class Bind(BaseModel):
    model_config = ConfigDict(extra="forbid")

    installation_id: int = Field(gt=0)
    state: str = Field(min_length=10, max_length=1000)
    code: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.-]+$")
    """The OAuth code GitHub sends with the installation when the app requests user authorization during
    installation (TEMPA-228): the proof that the person can see the installation on GitHub."""


NOT_YOURS = (
    "this installation is not one of yours on GitHub, or GitHub did not confirm it: install the app again"
)
UNINSTALL = (
    "Tempa forgot the installation, but the app can still read the repo until it is uninstalled on GitHub: "
    "Settings → Applications → Installed GitHub Apps (for an organisation, its settings) → Configure → "
    "Uninstall."
)


@router.post("/bind")
def bind_installation(
    body: Bind,
    request: Request,
    principal: Owner,
    session: SessionDep,
    settings: SettingsDep,
    clients: ClientsDep,
) -> dict[str, Any]:
    """Bind the installation GitHub sent back to the tenant (after `/install`). Rate-limited per address
    (429). 503 until the app's OAuth client is configured; 403 for a state that is not this tenant's and this
    person's, expired or used before, or an installation the person cannot see on GitHub (the OAuth code
    GitHub sent with it, TEMPA-228); 404 for an installation GitHub does not know; 409 for one another tenant
    has. Audited `github_app.bind`."""
    _owner(principal)
    _enabled(settings)
    refusal = ratelimit.ip_refusal(request, settings, "github_app_bind")
    if refusal is not None:
        raise ratelimit.too_many(refusal)
    if not (settings.github_app_client_id and settings.github_app_client_secret):
        raise HTTPException(
            503,
            "binding needs the GitHub App's OAuth client (TEMPA_GITHUB_APP_CLIENT_ID and _SECRET); ask the "
            "installation's operators",
        )
    state = github_app.read_state(settings, body.state, principal.tenant_id, principal.actor)
    if state is None:
        raise HTTPException(403, "this install was not started here by you, or it expired: start it again")
    if not github_app.spend_state(session, principal.tenant_id, state):
        raise HTTPException(403, "this install was used to bind already: start it again")
    session.commit()  # single-use, whatever GitHub answers below
    api = clients.app_api(settings)
    if body.code is None:
        raise HTTPException(403, NOT_YOURS)
    try:
        mine = api.user_installations(body.code)
    except AppError as exc:
        _fail(exc)
    except httpx.HTTPError as exc:
        log.warning("github app: user installations for %s: %s", principal.tenant_id, failure(exc))
        raise HTTPException(403, NOT_YOURS) from None
    if body.installation_id not in mine:
        raise HTTPException(403, NOT_YOURS)
    installation = api.installation(body.installation_id)
    if installation is None:
        raise HTTPException(404, "GitHub does not know this installation of the app")
    try:
        binding = github_app.bind(session, principal.tenant_id, installation, principal.actor)
    except AppError as exc:
        _fail(exc)
    return {"binding": binding, "credentials": tenant_settings.GITHUB_APP}


@router.delete("")
def unbind_installation(principal: Owner, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """Forget the tenant's installation. The app keeps its access on GitHub until it is uninstalled there,
    which the answer says (`uninstall`, TEMPA-228). Audited `github_app.unbind`."""
    _owner(principal)
    _enabled(settings)
    unbound = github_app.unbind(session, principal.tenant_id, principal.actor)
    return {"unbound": unbound, "uninstall": UNINSTALL if unbound else None}


# --- the webhook -------------------------------------------------------------------------------------------


def _source_of(settings: Settings, tenant_id: str) -> ConfigSourceSettings | None:
    """The tenant's `github` source read through the app, if that is what it syncs."""
    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        effective = tenant_settings.load(session, settings, tenant_id)
        names = tenant_settings.secret_names(session, tenant_id)
        source = tenant_settings.syncable_source(effective, settings, names)
        session.rollback()
    if isinstance(source, ConfigSourceSettings) and source.credentials == tenant_settings.GITHUB_APP:
        return source
    return None


def check_pull_request(settings: Settings, clients: Clients, tenant_id: str, repo: str, sha: str) -> None:
    """Validate a pull request's head and post a commit status with the diff summary against live. Never
    raises: a failure becomes an `error` status (and the log)."""
    target = f"{settings.web_url.rstrip('/')}/config"
    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        try:
            source = app_source(session, settings, clients, tenant_id)  # the same credentials as the sync
        except Exception as exc:
            log.warning("github app: no installation token for %s: %s", tenant_id, failure(exc))
            return
        try:
            source.set_status(repo, sha, "pending", "Tempa is validating the config", target)
            state, description = github_app.check_summary(_checked(session, source, tenant_id, repo, sha))
            source.set_status(repo, sha, state, description, target)
        except Exception as exc:
            log.warning(
                "github app: could not check %s@%s for %s: %s", repo, sha[:12], tenant_id, failure(exc)
            )
            with contextlib.suppress(Exception):  # the failure is logged already
                source.set_status(repo, sha, "error", "Tempa could not check this commit", target)
        session.rollback()


def _checked(session: Session, source: ConfigSource, tenant_id: str, repo: str, sha: str) -> dict[str, Any]:
    """The commit's tree validated and compared with live, as a publish would see it."""
    with tempfile.TemporaryDirectory(prefix="tempa-pr-") as tmp:
        source.fetch(repo, sha, Path(tmp))
        bundle = config_store.bundle_from_dir(Path(tmp))
    return drafts.check(session, tenant_id, bundle)  # the same check as `tempa config diff` (TEMPA-083)


def _refuse() -> NoReturn:
    raise HTTPException(401)


@router.post("/webhook", status_code=202)
async def webhook(
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
    session: SessionDep,
    clients: ClientsDep,
    x_github_event: Annotated[str, Header()] = "",
    x_hub_signature_256: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """The GitHub App's webhook: verified with the app's webhook secret (constant time; a bare 401
    otherwise), then routed by the installation to the tenant that bound it. A push to the config branch syncs
    it (once per delivery); a pull request to it gets a `tempa/config` commit status with the diff against
    live; the app uninstalled forgets the binding."""
    _enabled(settings)
    _ip_first(request, settings)  # before reading the body or checking the signature (TEMPA-231)
    body = await request.body()
    if not github_app.signature_ok(settings, body, x_hub_signature_256):
        _refuse()
    try:
        payload = json.loads(body)
    except ValueError:
        return {"status": "ignored", "reason": "not JSON"}
    if x_github_event == "ping":
        return {"status": "pong"}
    installation = payload.get("installation") if isinstance(payload, dict) else None
    installation_id = installation.get("id") if isinstance(installation, dict) else None
    if not isinstance(installation_id, int):
        return {"status": "ignored", "reason": "no installation"}
    tenant_id = await asyncio.to_thread(github_app.tenant_for_installation, session, installation_id)
    if tenant_id is None:
        return {"status": "ignored", "reason": "an installation no tenant bound"}
    if x_github_event == "installation" and payload.get("action") in ("deleted", "suspend"):
        return await asyncio.to_thread(_uninstalled, settings, tenant_id, str(payload.get("action")))
    source = await asyncio.to_thread(_source_of, settings, tenant_id)
    repository = payload.get("repository")
    repo = str(repository.get("full_name") or "") if isinstance(repository, dict) else ""
    if source is None or source.branch_of(repo) is None:
        return {"status": "ignored", "reason": "not the tenant's config repo through the app"}
    if x_github_event == "push":
        return await _push(request, background, settings, clients, tenant_id, source, repo, payload)
    if x_github_event == "pull_request":
        return _pull_request(background, settings, clients, tenant_id, source, repo, payload)
    return {"status": "ignored", "reason": f"event {x_github_event}"}


def _uninstalled(settings: Settings, tenant_id: str, action: str) -> dict[str, Any]:
    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        github_app.unbind(session, tenant_id, "github:app", reason=f"installation {action} on GitHub")
    return {"status": "unbound"}


async def _push(
    request: Request,
    background: BackgroundTasks,
    settings: Settings,
    clients: Clients,
    tenant_id: str,
    source: ConfigSourceSettings,
    repo: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    event = push_events.parse(request.headers, payload)
    wanted = push_events.matches(event, {source.branch_of(repo) or source.branch})
    run_id = await asyncio.to_thread(
        _start_run, settings, tenant_id, event, "queued" if wanted else "ignored"
    )
    if run_id is None:
        return {"status": "duplicate", "delivery": event.delivery_id}
    if not wanted:
        return {"status": "ignored", "reason": f"ref {event.ref_text() or '(a deleted branch)'}"}
    background.add_task(
        catch_up_once,
        settings,
        tenant_id,
        clients=clients,
        trigger="webhook",
        actor="webhook:github-app",
        channel="webhook",
        run_id=run_id,
    )
    return {"status": "accepted"}


def _pull_request(
    background: BackgroundTasks,
    settings: Settings,
    clients: Clients,
    tenant_id: str,
    source: ConfigSourceSettings,
    repo: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    pull = payload.get("pull_request")
    if not isinstance(pull, dict) or payload.get("action") not in PR_ACTIONS:
        return {"status": "ignored", "reason": f"pull_request {payload.get('action')}"}
    base = (pull.get("base") or {}).get("ref")
    head = pull.get("head")
    head = head if isinstance(head, dict) else {}
    sha = head.get("sha")
    if base != source.branch_of(repo) or not isinstance(sha, str) or not sha:
        return {"status": "ignored", "reason": f"a pull request to {base}"}
    head_repo = head.get("repo")
    head_repo = head_repo if isinstance(head_repo, dict) else {}
    if str(head_repo.get("full_name") or "").lower() != repo.lower() and not source.check_fork_pull_requests:
        # A fork's pull request is only checked when the tenant asked for it (TEMPA-221).
        return {"status": "ignored", "reason": "a pull request from a fork (check_fork_pull_requests is off)"}
    background.add_task(check_pull_request, settings, clients, tenant_id, repo, sha)
    return {"status": "checking", "sha": sha}
