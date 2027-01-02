"""Config sync (GitHub and any Git URL), config versions and rollback.

Every tenant with a config source it may sync (its platform settings, TEMPA-052; the home tenant falls back to
`TEMPA_CONFIG_*`) is synced, each ingest in its own session bound to its tenant:

- kind `github`: GitHub's push webhook (`POST /v1/config/webhook`) is routed to the tenant whose config repo
  or overlay the push is from, then verified with that tenant's `webhook_secret` (the installation's
  `TEMPA_GITHUB_WEBHOOK_SECRET` for the home tenant without one); the repo is read with the tenant's own
  `git_token`, or for the home tenant `TEMPA_GITHUB_TOKEN` (TEMPA-053 follow-ups, TEMPA-079).
- kind `git` (TEMPA-079): any Git URL, read with the system git (`services/git_client.py`) with the tenant's
  deploy key or token. A push webhook from GitLab, Bitbucket or Azure DevOps (`POST
  /v1/config/webhook/git/{tenant}`, the tenant's `webhook_secret`) triggers a sync of that tenant.
- for both: the catch-up polls every tenant's head on its own interval, and a platform owner can sync now
  (`POST /v1/config/sync`) and read the source's state (`GET /v1/config/source`).
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import Headers

from tempa_api import audit, ratelimit
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep, get_engine
from tempa_api.db.models import ConfigBundle, ConfigVersion, Tenant
from tempa_api.db.rls import bind_tenant
from tempa_api.ratelimit import TenantOverrides
from tempa_api.secret_store import KekProvider, kek_provider
from tempa_api.services import (
    config_store,
    git_url,
    github_app,
    publish,
    push_events,
    source_switch,
    sync_history,
    tenant_secrets,
    tenant_settings,
)
from tempa_api.services import versions as versions_service
from tempa_api.services.git_client import BranchMissing, Credentials, GitClient, GitError, HostKeyChanged
from tempa_api.services.github import ConfigSource, GitHub, PullRequests
from tempa_api.services.sync_status import TRACKER, SyncRun, Trigger, failure, now
from tempa_api.services.tenant_settings import AnySourceSettings, ConfigSourceSettings, GitSourceSettings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/config", tags=["config"])

ConfigReader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]
RollbackActor = Annotated[Principal, Depends(require_any(Permission.CONFIG_ROLLBACK))]
SourceOwner = Annotated[Principal, Depends(require_any(Permission.TENANT_SETTINGS))]

CHECK_SOURCES_EVERY = 60.0
"""Seconds: the catch-up loop wakes at least this often, so a new or changed config source is picked up."""
_TENANT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass(frozen=True)
class Clients:
    """How Tempa reaches config sources: a GitHub API client per token, and the git client. Tests replace
    them (a fake GitHub, a git client allowed to read local bare repositories)."""

    github: Callable[[str], ConfigSource] = GitHub
    git: GitClient = field(default_factory=GitClient)
    app_api: Callable[[Settings], github_app.AppClient] = github_app.app_client
    """The GitHub App's own API client (TEMPA-080): installations and installation tokens."""
    pulls: Callable[[str], PullRequests] = GitHub
    """GitHub's pull requests with an installation token (TEMPA-089)."""


def get_clients() -> Clients:
    return Clients()


ClientsDep = Annotated[Clients, Depends(get_clients)]


class NoCredentials(GitError):
    """The tenant's config source has no credentials Tempa may use."""


def verify_signature(secret: str, body: bytes, signature: str | None) -> None:
    if not signature_ok(secret, body, signature):
        _refuse()


def signature_ok(secret: str, body: bytes, signature: str | None) -> bool:
    """`sha256=<hex>` HMAC of the body (GitHub's X-Hub-Signature-256, Bitbucket's X-Hub-Signature)."""
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(expected.encode(), (signature or "").encode())


def _session(settings: Settings) -> Session:
    return sessionmaker(get_engine(settings), expire_on_commit=False)()


# --- credentials: the tenant's own, else (home tenant only) the installation's -----------------------------


def _reveal(session: Session, kek: KekProvider | None, tenant_id: str, name: str | None) -> bytes | None:
    return tenant_secrets.reveal(session, kek, tenant_id, name) if name else None


def github_token(
    session: Session,
    settings: Settings,
    kek: KekProvider | None,
    tenant_id: str,
    origin: ConfigSourceSettings,
) -> str | None:
    """The token a `github` source is read with: the tenant's `git_token` (or the one `credentials` names),
    else for the home tenant `TEMPA_GITHUB_TOKEN`, else None."""
    value = _reveal(session, kek, tenant_id, origin.secret_name)
    if value is not None:
        return value.decode()
    if tenant_settings.may_use_installation_token(tenant_id, settings):
        return settings.github_token
    return None


def github_client(
    session: Session,
    settings: Settings,
    kek: KekProvider | None,
    clients: Clients,
    tenant_id: str,
    origin: ConfigSourceSettings,
) -> ConfigSource:
    if origin.credentials == tenant_settings.GITHUB_APP:
        return app_source(session, settings, clients, tenant_id)
    token = github_token(session, settings, kek, tenant_id, origin)
    if not token:
        raise NoCredentials(f"no GitHub token: the tenant secret {origin.secret_name} is not set")
    return clients.github(token)


def app_source(session: Session, settings: Settings, clients: Clients, tenant_id: str) -> ConfigSource:
    """GitHub read with an installation token of the tenant's own installation of the GitHub App (TEMPA-080):
    never the installation-wide TEMPA_GITHUB_TOKEN, also not for the home tenant."""
    if not settings.github_app_enabled():
        raise NoCredentials("the GitHub App is not configured on this installation")
    platform = session.scalar(select(Tenant.platform_settings).where(Tenant.id == tenant_id))
    binding = github_app.binding_of(platform)
    if binding is None:
        raise NoCredentials(
            "the tenant has not installed the GitHub App (POST /v1/config/github-app/install)"
        )
    return clients.github(clients.app_api(settings).installation_token(binding["installation_id"]))


def git_credentials(
    session: Session, kek: KekProvider | None, tenant_id: str, origin: GitSourceSettings
) -> Credentials:
    """The deploy key or token a `git` source names, from the tenant's secret store (never the
    installation's)."""
    auth = origin.auth
    if auth.type == "none":
        return Credentials()
    value = _reveal(session, kek, tenant_id, auth.secret)
    if value is None:
        raise NoCredentials(
            f"the tenant secret {auth.secret} is not set (or does not decrypt): "
            + (
                f"generate it (POST /v1/tenant/secrets/{auth.secret}/generate) and add its public key "
                "as a read-only deploy key"
                if auth.type == "ssh_key"
                else f"store it (PUT /v1/tenant/secrets/{auth.secret})"
            )
        )
    return Credentials(auth.type, value, auth.username or Credentials.username)


def app_installation_token(session: Session, settings: Settings, clients: Clients, tenant_id: str) -> str:
    """An installation token of the tenant's own installation of the GitHub App (TEMPA-080); NoCredentials
    when the app is not configured or not installed."""
    if not settings.github_app_enabled():
        raise NoCredentials("the GitHub App is not configured on this installation")
    platform = session.scalar(select(Tenant.platform_settings).where(Tenant.id == tenant_id))
    binding = github_app.binding_of(platform)
    if binding is None:
        raise NoCredentials("the tenant has not installed the GitHub App")
    return clients.app_api(settings).installation_token(binding["installation_id"])


def repo_credentials(
    session: Session,
    settings: Settings,
    kek: KekProvider | None,
    clients: Clients,
    tenant_id: str,
    origin: AnySourceSettings,
) -> Credentials:
    """What git reads and pushes the source's repo with (TEMPA-090, TEMPA-089): a `git` source's deploy key
    or token; a `github` source's token, or an installation token of the tenant's GitHub App, over HTTPS."""
    if isinstance(origin, GitSourceSettings):
        return git_credentials(session, kek, tenant_id, origin)
    if origin.credentials == tenant_settings.GITHUB_APP:
        token = app_installation_token(session, settings, clients, tenant_id)
    else:
        token = github_token(session, settings, kek, tenant_id, origin) or ""
    if not token:
        raise NoCredentials(f"no GitHub token: the tenant secret {origin.secret_name} is not set")
    return Credentials("https_token", token.encode())


def webhook_secret(
    session: Session, settings: Settings, kek: KekProvider | None, tenant_id: str
) -> str | None:
    """The secret a tenant's webhooks are verified with: its `webhook_secret`, else for the home tenant
    `TEMPA_GITHUB_WEBHOOK_SECRET`, else None (every delivery is refused)."""
    value = _reveal(session, kek, tenant_id, "webhook_secret")
    if value is not None:
        return value.decode()
    if tenant_settings.may_use_installation_token(tenant_id, settings):
        return settings.github_webhook_secret
    return None


def _tenant_webhook(settings: Settings, tenant_id: str) -> tuple[str | None, AnySourceSettings | None]:
    """The tenant's webhook secret and syncable config source, read inside that tenant. Nothing is written:
    the secret's use is recorded only once a delivery verified (`_webhook_used`, TEMPA-231)."""
    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        secret = webhook_secret(session, settings, kek_provider(settings), tenant_id)
        effective = tenant_settings.load(session, settings, tenant_id)
        names = tenant_settings.secret_names(session, tenant_id)
        source = tenant_settings.syncable_source(effective, settings, names)
        session.rollback()  # not reveal's last use: the delivery is not verified yet
    return secret, source


def _webhook_used(settings: Settings, tenant_id: str) -> None:
    """Record the use of the tenant's `webhook_secret` after a delivery verified with it."""
    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        tenant_secrets.mark_used(session, tenant_id, "webhook_secret")
        session.commit()


def _ip_first(request: Request, settings: Settings) -> None:
    """The per-address webhook limit, before any lookup or decryption (TEMPA-231)."""
    refusal = ratelimit.ip_refusal(request, settings, "webhook")
    if refusal is not None:
        raise ratelimit.too_many(refusal)


def _webhook_limits(settings: Settings, tenant_id: str, overrides: TenantOverrides) -> list[ratelimit.Limit]:
    """The `config_webhook` bucket of a tenant, with its override (read inside that tenant: an unknown tenant
    has none, and gets the default like any other)."""
    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        found = overrides.of(session, tenant_id)
        session.rollback()
    return ratelimit.tenant_limits(
        "config_webhook", tenant=tenant_id, device=None, settings=settings, overrides=found
    )


def _start_run(
    settings: Settings, tenant_id: str, event: push_events.PushEvent, outcome: str
) -> uuid.UUID | None:
    """A webhook delivery's run (queued, or ignored); None when its delivery id was seen before."""
    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        run_id = sync_history.start(
            session,
            tenant_id,
            "webhook",
            actor=f"webhook:{event.sender}",
            sender=event.sender,
            delivery_id=event.delivery_id,
            ref=event.ref_text(),
            outcome=outcome,
        )
        session.commit()
    return run_id


def _record_run(
    settings: Settings, tenant_id: str, run: SyncRun, run_id: uuid.UUID | None, actor: str | None
) -> None:
    """A run's outcome: this replica's tracker (the operator's health view) and the tenant's history. A
    failure to write the history is logged, never raised: the sync itself is done."""
    TRACKER.record(run)
    try:
        with _session(settings) as session:
            bind_tenant(session, tenant_id)
            sync_history.finish(session, tenant_id, run_id, run, actor)
            session.commit()
    except Exception:
        log.exception("could not record the config sync of tenant %s", tenant_id)


# --- syncing -----------------------------------------------------------------------------------------------


def _ingest_in_background(
    settings: Settings,
    clients: Clients,
    tenant_id: str,
    origin: ConfigSourceSettings,
    repo: str,
    sha: str,
    actor: str,
) -> None:
    with _session(settings) as session:
        # The push belongs to this tenant's config source: the ingest works inside that tenant, like a request
        # of that tenant (row-level security).
        bind_tenant(session, tenant_id)
        source: ConfigSource | None = None
        try:
            source = github_client(session, settings, kek_provider(settings), clients, tenant_id, origin)
            result = publish.ingest_push(
                session, settings, source, origin, repo, sha, actor, tenant_id=tenant_id
            )
        except Exception as exc:
            log.exception("config ingest failed for %s@%s (tenant %s)", repo, sha, tenant_id)
            TRACKER.record(SyncRun(tenant_id, now(), "webhook", "error", version=sha, error=failure(exc)))
            session.rollback()
            if source is not None:
                try:
                    source.set_status(
                        repo, sha, "error", "Tempa could not process this commit", settings.public_url
                    )
                except Exception as status_exc:  # noqa: BLE001 - the error is already recorded
                    log.warning("config: no error status on %s@%s (%s)", repo, sha[:12], failure(status_exc))
            return
    TRACKER.record(
        SyncRun(
            tenant_id,
            now(),
            "webhook",
            "ingested",
            version=result.version.source_ref,
            status=result.version.status,
        )
    )


def pin_host_keys(session: Session, tenant_id: str, host: str, known_hosts: tuple[str, ...]) -> None:
    """Store host keys git saw for the first time (trust on first use), audited."""
    if not tenant_settings.pin_known_hosts(session, tenant_id, known_hosts):
        return
    log.info("tenant %s: pinned the SSH host key(s) of %s", tenant_id, host)
    audit.record(
        session,
        tenant_id=tenant_id,
        actor="tempa:sync",
        action=audit.Action.CONFIG_SOURCE_CHANGE,
        target=host,
        channel="catch-up",
        details={"git_known_hosts": "pinned", "host": host, "keys": len(known_hosts)},
    )
    session.commit()


def catch_up_once(
    settings: Settings,
    tenant_id: str,
    *,
    clients: Clients | None = None,
    revalidate: bool = False,
    trigger: Trigger = "catch_up",
    actor: str = "tempa:catch-up",
    channel: str = "catch-up",
    run_id: uuid.UUID | None = None,
) -> None:
    """One sync of one tenant's config source (the catch-up, a generic webhook, "sync now"): nothing when it
    has none it may sync; a new version when the head is new. Never raises: the outcome goes to the log, the
    sync status (`TRACKER`) and the tenant's sync history (`run_id`: the queued run it finishes)."""
    clients = clients or Clients()
    kind = trigger
    kek = kek_provider(settings)
    pins: list[tuple[str, ...]] = []

    def done(run: SyncRun) -> None:
        _record_run(settings, tenant_id, run, run_id, actor)

    with _session(settings) as session:
        bind_tenant(session, tenant_id)
        effective = tenant_settings.load(session, settings, tenant_id)
        names = tenant_settings.secret_names(session, tenant_id)
        origin = tenant_settings.syncable_source(effective, settings, names)
        if origin is None:
            session.rollback()
            done(SyncRun(tenant_id, now(), kind, "skipped"))
            return
        where = origin.host if isinstance(origin, GitSourceSettings) else origin.repo
        try:
            if isinstance(origin, GitSourceSettings):
                result = publish.sync_git(
                    session,
                    clients.git,
                    origin,
                    git_credentials(session, kek, tenant_id, origin),
                    tenant_id=tenant_id,
                    known_hosts=effective.git_known_hosts,
                    pinned=pins.append,
                    actor=actor,
                    channel=channel,
                    revalidate=revalidate,
                )
            else:
                source = github_client(session, settings, kek, clients, tenant_id, origin)
                result = publish.catch_up(
                    session, settings, source, origin, tenant_id=tenant_id, revalidate=revalidate
                )
        except Exception as exc:
            if isinstance(exc, GitError):  # expected (no access, a changed host key): its message is safe
                log.warning("config catch-up failed for %s (tenant %s): %s", where, tenant_id, exc)
            else:
                log.exception("config catch-up failed for %s (tenant %s)", where, tenant_id)
            error_run: SyncRun | None = SyncRun(tenant_id, now(), kind, "error", error=failure(exc))
            session.rollback()
            result = None
        else:
            error_run = None
        if pins:
            pin_host_keys(session, tenant_id, where, pins[-1])
    if error_run is not None:
        done(error_run)
        return
    if result is None:
        done(SyncRun(tenant_id, now(), kind, "up_to_date"))
        return
    log.info(
        "config catch-up ingested %s for %s: %s", result.version.source_ref, tenant_id, result.version.status
    )
    done(
        SyncRun(
            tenant_id,
            now(),
            kind,
            "ingested",
            version=result.version.source_ref,
            status=result.version.status,
        )
    )


def sync_intervals(settings: Settings) -> dict[str, int]:
    """Every tenant with a config source and its catch-up interval in seconds (0: no catch-up)."""
    with _session(settings) as session:
        sources = tenant_settings.config_sources(session, settings)
    return {tenant: origin.sync_interval_seconds for tenant, origin in sources.items()}


def due(intervals: Mapping[str, int], last: Mapping[str, float], now: float) -> list[str]:
    """The tenants whose catch-up is due: never checked yet, or checked at least their interval ago."""
    return [
        tenant
        for tenant, every in sorted(intervals.items())
        if every > 0 and (tenant not in last or now - last[tenant] >= every)
    ]


def seconds_to_next(intervals: Mapping[str, int], last: Mapping[str, float], now: float) -> float:
    """How long the loop may sleep: until the next tenant is due, at most `CHECK_SOURCES_EVERY`."""
    waits = [last[t] + every - now if t in last else 0.0 for t, every in intervals.items() if every > 0]
    return max(1.0, min([CHECK_SOURCES_EVERY, *waits]))


async def catch_up_loop(settings: Settings) -> None:
    """The safety net behind the webhook, per tenant: at startup (also retrying a head an older version
    rejected) and then every `sync_interval_seconds` of the tenant's config source. Runs for every kind of
    source, with or without the installation's GitHub token."""
    clients = Clients()
    last: dict[str, float] = {}
    running: dict[str, asyncio.Future[None]] = {}
    while True:
        try:
            intervals = await asyncio.to_thread(sync_intervals, settings)
        except Exception:
            log.exception("could not read the tenants' config sources")
            intervals = {}
        for tenant in due(intervals, last, time.monotonic()):
            await catch_up_bounded(settings, tenant, clients, tenant not in last, running)
            last[tenant] = time.monotonic()
        await asyncio.sleep(seconds_to_next(intervals, last, time.monotonic()))


SOURCE_TIMEOUT_SECONDS = 120.0
"""How long the catch-up loop waits for one tenant's source (TEMPA-235): a slow Git server no longer holds up
every other tenant's catch-up. The git commands keep their own timeouts and finish in the background."""


async def catch_up_bounded(
    settings: Settings,
    tenant: str,
    clients: Clients,
    revalidate: bool,
    running: dict[str, asyncio.Future[None]],
    timeout: float = SOURCE_TIMEOUT_SECONDS,
) -> None:
    """One tenant's catch-up, waited for at most `timeout`; one still running is not started a second time."""
    task = running.get(tenant)
    if task is not None and not task.done():
        log.warning("config catch-up for tenant %s is still running; skipped this round", tenant)
        return
    task = asyncio.ensure_future(
        asyncio.to_thread(catch_up_once, settings, tenant, clients=clients, revalidate=revalidate)
    )
    running[tenant] = task
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout)
    except TimeoutError:
        log.warning(
            "config catch-up for tenant %s takes longer than %.0fs; going on with the other tenants",
            tenant,
            timeout,
        )


def _payload(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@router.post("/webhook", status_code=202)
async def webhook(
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
    clients: ClientsDep,
    session: SessionDep,
    x_github_event: Annotated[str, Header()] = "",
    x_hub_signature_256: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """GitHub's push webhook for `github` sources. The push is routed by its repo to the one tenant whose
    config repo or overlay it is, then verified with that tenant's webhook secret (TEMPA-053 follow-up 2); a
    push no tenant has is verified with the installation's secret, then ignored.

    Rate-limited per client address before any work (TEMPA-231); every refusal is the same bare 401, also
    when the installation has no secret of its own, so the answer never tells whether a repo is a tenant's
    config source. The secret's use is recorded only after the signature verified."""
    _ip_first(request, settings)
    body = await request.body()
    payload = _payload(body)
    repository = payload.get("repository")
    repo = str(repository.get("full_name") or "") if isinstance(repository, dict) else ""
    sources = await asyncio.to_thread(tenant_settings.config_sources, session, settings)
    tenants = tenant_settings.tenants_for_repo(sources, repo) if repo else []
    if len(tenants) == 1:
        secret, _ = await asyncio.to_thread(_tenant_webhook, settings, tenants[0])
    else:
        if not settings.github_webhook_secret:
            log.warning("config webhook: TEMPA_GITHUB_WEBHOOK_SECRET is not configured; delivery refused")
        secret = settings.github_webhook_secret
    if not secret:  # the repo's tenant (or the installation) has no webhook secret: nothing can be verified
        _refuse()
    verify_signature(secret, body, x_hub_signature_256)
    if len(tenants) == 1:
        await asyncio.to_thread(_webhook_used, settings, tenants[0])
    if x_github_event == "ping":
        return {"status": "pong"}
    if x_github_event != "push":
        return {"status": "ignored", "reason": f"event {x_github_event}"}
    if not tenants:
        log.warning("config webhook: no tenant has %r as its config source; push ignored", repo)
        return {"status": "ignored", "reason": f"repo {repo}"}
    if len(tenants) > 1:
        log.error(
            "config webhook: %r is the config source of several tenants %s; push ignored", repo, tenants
        )
        return {"status": "ignored", "reason": f"repo {repo} belongs to several tenants"}
    tenant_id = tenants[0]
    origin = sources[tenant_id]
    assert isinstance(origin, ConfigSourceSettings)  # tenants_for_repo matches github sources only
    if payload.get("ref") != f"refs/heads/{origin.branch_of(repo)}":
        return {"status": "ignored", "reason": f"ref {payload.get('ref')}"}
    sha = str(payload.get("after") or "")
    if not sha or set(sha) == {"0"}:
        return {"status": "ignored", "reason": "branch deleted"}
    pusher, sender = payload.get("pusher"), payload.get("sender")
    actor = (
        (pusher.get("name") if isinstance(pusher, dict) else None)
        or (sender.get("login") if isinstance(sender, dict) else None)
        or "github"
    )
    background.add_task(
        _ingest_in_background, settings, clients, tenant_id, origin, repo, sha, f"github:{actor}"
    )
    return {"status": "accepted", "sha": sha}


def _refuse() -> NoReturn:
    """Every refused delivery gets the same bare 401: no reason, so the endpoint tells nobody which tenants
    exist, which have a secret or which check failed."""
    raise HTTPException(401)


def _basic_password(authorization: str | None) -> str | None:
    if not authorization or not authorization.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(authorization[6:].strip(), validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None
    return decoded.partition(":")[2]


def generic_webhook_ok(secret: str, body: bytes, headers: Headers) -> bool:
    """A push webhook from any Git host, verified with the tenant's webhook secret in the way the host sends
    it: GitLab's `X-Gitlab-Token`, an HMAC `X-Hub-Signature-256`/`X-Hub-Signature` (`sha256=`, Bitbucket and
    GitHub), a shared-secret `X-Tempa-Token` header, or Basic auth with the secret as the password (Azure
    DevOps service hooks)."""
    expected = secret.encode()
    tokens = [
        headers.get("x-gitlab-token"),
        headers.get("x-tempa-token"),
        _basic_password(headers.get("authorization")),
    ]
    if any(t is not None and hmac.compare_digest(t.encode(), expected) for t in tokens):
        return True
    signatures = [headers.get("x-hub-signature-256"), headers.get("x-hub-signature")]
    return any(s is not None and signature_ok(secret, body, s) for s in signatures)


def _branches(source: AnySourceSettings) -> set[str]:
    """The branches a push must be to for a sync: the source's, and a GitHub source's overlay branch."""
    if isinstance(source, ConfigSourceSettings) and source.overlay_repo:
        return {source.branch, source.overlay_branch}
    return {source.branch}


async def verified_delivery(
    tenant: str, request: Request, settings: Settings
) -> tuple[bytes, AnySourceSettings | None]:
    """A tenant's webhook delivery once it is verified (any other is a bare 401 or a 429): its body, and the
    tenant's config source. In the order `git_webhook` describes."""
    _ip_first(request, settings)
    body = await request.body()
    if not _TENANT_ID.match(tenant):
        _refuse()
    secret, source = await asyncio.to_thread(_tenant_webhook, settings, tenant)
    if not secret or not generic_webhook_ok(secret, body, request.headers):
        _refuse()
    limits = await asyncio.to_thread(_webhook_limits, settings, tenant, request.app.state.tenant_overrides)
    refusal = ratelimit.get_rate_limiter(request).admit(limits)
    if refusal is not None:
        raise ratelimit.too_many(refusal)
    await asyncio.to_thread(_webhook_used, settings, tenant)
    return body, source


@router.post("/source/webhook/{tenant}", status_code=202)
@router.post("/webhook/git/{tenant}", status_code=202, include_in_schema=False)
async def git_webhook(
    tenant: str, request: Request, background: BackgroundTasks, settings: SettingsDep, clients: ClientsDep
) -> dict[str, Any]:
    """A push webhook from GitHub, GitLab, Bitbucket, Azure DevOps or any Git host, for one tenant (TEMPA-079,
    TEMPA-081; `/v1/config/webhook/git/{tenant}` is the older path, kept as an alias).

    - Rate-limited per client address before any work (`webhook`, 429), then verified with the tenant's
      `webhook_secret` in constant time; every refusal is the same bare 401, so the endpoint tells nobody
      which tenants exist. Only then the tenant's bucket (`config_webhook`) is counted and the secret's use
      recorded (TEMPA-231): nobody without the secret can use up a tenant's deliveries.
    - Only a push to the source's branch syncs; other events and other branches are answered `ignored`.
    - Idempotent per delivery id: a redelivery answers `duplicate` and syncs nothing.
    - The payload is not trusted for what to publish: the sync reads the branch head itself."""
    body, source = await verified_delivery(tenant, request, settings)
    event = push_events.parse(request.headers, _payload(body))
    if event.kind == "ping":
        return {"status": "pong"}
    if source is None:
        return {"status": "ignored", "reason": "no config source"}
    if event.kind != "push":
        return {"status": "ignored", "reason": f"event {event.event}"}
    wanted = push_events.matches(event, _branches(source))
    run_id = await asyncio.to_thread(_start_run, settings, tenant, event, "queued" if wanted else "ignored")
    if run_id is None:
        return {"status": "duplicate", "delivery": event.delivery_id}
    if not wanted:
        return {"status": "ignored", "reason": f"ref {event.ref_text() or '(a deleted branch)'}"}
    background.add_task(
        catch_up_once,
        settings,
        tenant,
        clients=clients,
        trigger="webhook",
        actor=f"webhook:{event.sender}",
        channel="webhook",
        run_id=run_id,
    )
    return {"status": "accepted"}


@router.post("/sync", status_code=202)
def sync_now(
    principal: SourceOwner,
    session: SessionDep,
    settings: SettingsDep,
    background: BackgroundTasks,
    clients: ClientsDep,
) -> dict[str, Any]:
    """Sync the tenant's config source now (platform owners): publishes the branch head when it is new. Runs
    in the background; `GET /v1/config/source` shows the outcome (`last_sync`)."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    effective = tenant_settings.load(session, settings, principal.tenant_id)
    names = tenant_settings.secret_names(session, principal.tenant_id)
    origin = tenant_settings.syncable_source(effective, settings, names)
    if origin is None:
        raise HTTPException(409, "this tenant has no config source it may sync")
    channel = audit.current_channel.get()
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.CONFIG_SYNC,
        target=principal.tenant_id,
        details={"kind": origin.kind, "trigger": "manual"},
    )
    run_id = sync_history.start(session, principal.tenant_id, "manual", actor=principal.actor)
    session.commit()
    background.add_task(
        catch_up_once,
        settings,
        principal.tenant_id,
        clients=clients,
        trigger="manual",
        actor=principal.actor,
        channel=channel,
        run_id=run_id,
    )
    return {"status": "accepted", "run": str(run_id) if run_id else None}


@router.get("/source/syncs")
def sync_runs(
    principal: SourceOwner, session: SessionDep, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> dict[str, Any]:
    """The tenant's last config syncs, newest first (platform owners): every "sync now" and push webhook
    delivery (queued, then its outcome; a delivery for another branch is `ignored`) and every catch-up poll
    that made a version or failed, with the version, its status and the error. Shared by the replicas."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    rows = sync_history.recent(session, principal.tenant_id, limit)
    return {"syncs": [sync_history.run_json(r) for r in rows]}


DEPLOY_KEY_HOSTS = {
    "github": "GitHub: the repo's Settings → Deploy keys → Add deploy key (leave write access off)",
    "gitlab": "GitLab: the project's Settings → Repository → Deploy keys → Add new key (no write access)",
    "bitbucket": "Bitbucket: the repository's Repository settings → Access keys → Add key (read-only)",
    "azure": "Azure DevOps: User settings → SSH public keys → New key (the key reads what that user reads)",
}


def _credentials_json(
    origin: AnySourceSettings, effective: tenant_settings.Effective, secrets: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    name = origin.secret_name
    meta = secrets.get(name) if name else None
    out: dict[str, Any] = {"secret": name, "present": meta is not None}
    if isinstance(origin, GitSourceSettings):
        out["type"] = origin.auth.type
        if origin.auth.type == "ssh_key":
            out["public_key"] = meta.get("public_key") if meta else None
            out["fingerprint"] = meta.get("fingerprint") if meta else None
            if meta:
                hosts = "; ".join(DEPLOY_KEY_HOSTS.values())
                out["instructions"] = f"Add this public key as a read-only deploy key on the repo. {hosts}"
            else:
                out["instructions"] = (
                    f"Generate a deploy key first: POST /v1/tenant/secrets/{name}/generate "
                    "(MCP generate_deploy_key)"
                )
        return out
    out["type"] = "github_token"
    if meta is None and effective.home:
        out["installation_fallback"] = True  # TEMPA_GITHUB_TOKEN
    return out


@router.get("/source")
def source_status(principal: SourceOwner, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """The tenant's config source as it syncs (platform owners): the source, its credentials (metadata
    only: for a deploy key the public key to add to the repo), the webhook to set up, the pinned SSH host
    keys, the last sync on this replica and the newest version. Never a secret value."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    tenant = principal.tenant_id
    effective = tenant_settings.load(session, settings, tenant)
    origin = effective.config_source
    rows = tenant_secrets.list_secrets(session, tenant)
    secrets = {r.name: tenant_secrets.metadata_json(r, None) for r in rows}
    newest = session.scalar(
        select(ConfigVersion)
        .where(ConfigVersion.tenant_id == tenant)
        .order_by(ConfigVersion.created_at.desc())
    )
    base = settings.public_url.rstrip("/")
    out: dict[str, Any] = {
        "tenant": tenant,
        "source": origin.model_dump() if origin else None,
        "from": effective.sources.get("config_source"),
        "syncable": origin is not None and tenant_settings.may_sync(tenant, settings, origin, set(secrets)),
        "credentials": _credentials_json(origin, effective, secrets) if origin else None,
        "webhook": None,
        "git_known_hosts": list(effective.git_known_hosts),
        "last_sync": TRACKER.of(tenant),
        "newest_version": _version_json(newest, None) if newest else None,
    }
    if origin is not None:
        own = "webhook_secret" in secrets
        generic = isinstance(origin, GitSourceSettings)
        out["webhook"] = {
            "url": f"{base}/v1/config/source/webhook/{tenant}" if generic else f"{base}/v1/config/webhook",
            "secret": "webhook_secret" if own or not effective.home else "TEMPA_GITHUB_WEBHOOK_SECRET",
            "secret_present": own or (effective.home and bool(settings.github_webhook_secret)),
            "branches": sorted(_branches(origin)),
            "setup": WEBHOOK_HOSTS if generic else None,
        }
    return out


MAX_TEST_TOKEN = 8192


class SourceTest(BaseModel):
    """`POST /v1/config/source/test`: a config source as `PATCH /v1/tenant/settings` takes it, and for a
    `git` source with `https_token` optionally the token typed into the form (used for this test only, never
    stored, logged or answered); without it, the source's stored secret."""

    model_config = ConfigDict(extra="forbid")

    config_source: tenant_settings.AnySource
    token: SecretStr | None = None


FailureReason = Literal["url", "credentials", "host_key", "branch", "access", "unreachable"]


def failure_reason(exc: Exception) -> FailureReason:
    """Why a connection test failed, so the form can say what to fix: the URL, missing credentials, a host
    key that is not the pinned one, a missing branch, credentials the server refused, or no answer at all."""
    if isinstance(exc, git_url.GitUrlError):
        return "url"
    if isinstance(exc, NoCredentials):
        return "credentials"
    if isinstance(exc, HostKeyChanged):
        return "host_key"
    if isinstance(exc, BranchMissing):
        return "branch"
    text = str(exc).lower()
    refused = ("permission denied", "authentication failed", "could not read username", "access denied")
    if any(hint in text for hint in (*refused, " 401", " 403", "not found")):
        return "access"
    return "unreachable"


def _test_credentials(
    session: Session, settings: Settings, clients: Clients, tenant_id: str, body: SourceTest
) -> Credentials:
    source = body.config_source
    typed = body.token.get_secret_value() if body.token else ""
    if typed and isinstance(source, GitSourceSettings) and source.auth.type == "https_token":
        return Credentials("https_token", typed.encode(), source.auth.username or Credentials.username)
    return repo_credentials(session, settings, kek_provider(settings), clients, tenant_id, source)


@router.post("/source/test")
def source_test(
    body: SourceTest, principal: SourceOwner, session: SessionDep, settings: SettingsDep, clients: ClientsDep
) -> dict[str, Any]:
    """Test a config source before saving it (platform owners): Tempa connects with its credentials (the
    stored secret, or a token typed into the form) and reads the branch head. Nothing is saved: not the
    source, not the token, not an SSH host key seen for the first time (`host_keys`, pinned by the first sync
    after saving). A failed test answers `ok: false` with git's (scrubbed) reason and what to fix
    (`reason`)."""
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))
    if body.token and len(body.token.get_secret_value()) > MAX_TEST_TOKEN:
        raise HTTPException(422, f"the token is longer than {MAX_TEST_TOKEN} characters")
    source = body.config_source
    effective = tenant_settings.load(session, settings, principal.tenant_id)
    pinned = tuple(effective.git_known_hosts)
    out: dict[str, Any] = {"ok": False, "branch": source.branch, "sha": None, "host_keys": []}
    try:
        credentials = _test_credentials(session, settings, clients, principal.tenant_id, body)
        url = git_url.parse(source_switch.repo_url(source))
        with clients.git.connect(url, credentials, pinned) as git:
            try:
                out["sha"] = git.head(source.branch)
            finally:
                out["host_keys"] = [line for line in git.known_hosts if line not in pinned]
    except (GitError, git_url.GitUrlError) as exc:
        log.info("config source test failed for tenant %s: %s", principal.tenant_id, exc)
        session.rollback()  # reading a secret records its use; a test leaves no trace
        return out | {"error": str(exc), "reason": failure_reason(exc)}
    session.rollback()
    return out | {"ok": True, "error": None, "reason": None}


WEBHOOK_HOSTS = {
    "github": "Settings → Webhooks → Add webhook: the URL as payload URL, content type application/json, the "
    "secret as Secret, just the push event",
    "gitlab": "Settings → Webhooks → Add new webhook: the URL, the secret as Secret token, trigger Push "
    "events (optionally only the branch)",
    "bitbucket": "Repository settings → Webhooks → Add webhook: the URL, the secret as Secret, trigger "
    "Repository push",
    "azure": "Project settings → Service hooks → Web Hooks, event Code pushed (the branch as filter): the "
    "URL, any user name and the secret as password (Basic authentication)",
}
"""Where each Git host takes the webhook (TEMPA-081): all are verified with the tenant's `webhook_secret`."""


def _version_json(
    v: ConfigVersion, overlay_repo: str | None, provenance: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """A version as the API answers it; with `provenance` (`services/versions.py`, TEMPA-271) also its
    `origin`, the `draft` it was published from and the newest rollback to it (`rolled_back`)."""
    base, _, overlay = (v.git_sha or "").partition("+")
    return {
        "id": str(v.id),
        # How the version is named: the git key for GitHub (as before TEMPA-078), else the source's ref.
        "sha": v.source_ref,
        "source": v.source,
        "source_ref": v.source_ref,
        "bundle_id": v.bundle_id,
        "created_by": v.created_by,
        "base_sha": base or None,
        # With an overlay (docs/config.md), the version is "<config sha>+<overlay short sha>".
        "overlay_sha": overlay or None,
        "overlay_repo": overlay_repo if overlay else None,
        "status": v.status,
        "live": v.status == "live",
        "errors": v.errors,
        "validated_at": v.validated_at.isoformat() if v.validated_at else None,
        "published_at": v.published_at.isoformat() if v.published_at else None,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        **(provenance or {}),
    }


def _overlay_repo(session: Session, settings: Settings, tenant_id: str) -> str | None:
    origin = tenant_settings.load(session, settings, tenant_id).config_source
    return origin.overlay_repo if isinstance(origin, ConfigSourceSettings) else None


@router.get("/versions")
def list_versions(principal: ConfigReader, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    versions = session.scalars(
        select(ConfigVersion)
        .where(ConfigVersion.tenant_id == principal.tenant_id)
        .order_by(ConfigVersion.created_at.desc())
        .limit(100)
    ).all()
    overlay = _overlay_repo(session, settings, principal.tenant_id)
    known = versions_service.provenance(session, principal.tenant_id, versions)
    return {"versions": [_version_json(v, overlay, known[v.id]) for v in versions]}


@router.get("/versions/{ref}")
def get_version(
    ref: str, principal: ConfigReader, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """One version, by its id or its ref (a sha prefix is enough), with where it came from."""
    version = version_by_ref(session, principal.tenant_id, ref)
    known = versions_service.provenance(session, principal.tenant_id, [version])
    return _version_json(version, _overlay_repo(session, settings, principal.tenant_id), known[version.id])


@router.get("/versions/{ref}/diff")
def diff_versions(
    ref: str,
    principal: ConfigReader,
    session: SessionDep,
    against: Annotated[str, Query(min_length=1, max_length=100)] = "previous",
) -> dict[str, Any]:
    """The version against another (TEMPA-271): `previous` (the default: the newest published version made
    before it), `live`, or any version's id or ref. Files with text diffs and, when both versions validated,
    what changes in the nodes, settings and assets (`semantic`, null otherwise)."""
    version = version_by_ref(session, principal.tenant_id, ref)
    other = (
        versions_service.against_version(session, version, against)
        if against in ("previous", "live")
        else version_by_ref(session, principal.tenant_id, against)
    )
    return versions_service.compare(session, version, other)


def _bundle_of(session: Session, version: ConfigVersion) -> ConfigBundle:
    bundle = session.get(ConfigBundle, (version.tenant_id, version.bundle_id)) if version.bundle_id else None
    if bundle is None:
        raise HTTPException(404, "this config version has no files in the config store (ingested before it)")
    return bundle


@router.get("/versions/{ref}/files")
def list_version_files(ref: str, principal: ConfigReader, session: SessionDep) -> dict[str, Any]:
    """The version's files: path, blob hash, mode and size (never their content)."""
    version = version_by_ref(session, principal.tenant_id, ref)
    bundle = _bundle_of(session, version)
    return {
        "version": str(version.id),
        "bundle_id": bundle.id,
        "files": [f.json() for f in config_store.files_of(session, bundle)],
    }


@router.get("/versions/{ref}/files/{path:path}")
def read_version_file(ref: str, path: str, principal: ConfigReader, session: SessionDep) -> Response:
    """One file of the version, as it was published: UTF-8 text as `text/plain`, anything else as an
    attachment. The ETag is the blob hash."""
    version = version_by_ref(session, principal.tenant_id, ref)
    found = config_store.read_file(session, _bundle_of(session, version), path)
    if found is None:
        raise HTTPException(404, "no such file in this config version")
    entry, data = found
    headers = {
        "ETag": f'"{entry.blob}"',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-cache",
        "X-Tempa-File-Mode": entry.mode,
    }
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        headers["Content-Disposition"] = "attachment"
        return Response(data, media_type="application/octet-stream", headers=headers)
    return Response(data, media_type="text/plain; charset=utf-8", headers=headers)


class RollbackRequest(BaseModel):
    sha: str | None = None
    """The version's ref (a sha prefix is enough), as before TEMPA-078."""
    version: str | None = None
    """Or the version's id, for a version of any source."""


@router.post("/rollback")
def rollback(
    body: RollbackRequest, principal: RollbackActor, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    check(principal, Permission.CONFIG_ROLLBACK, (principal.tenant_id,))
    ref = body.version or body.sha
    if not ref:
        raise HTTPException(422, "give the version's id (version) or its ref (sha)")
    version = version_by_ref(session, principal.tenant_id, ref)
    try:
        publish.rollback(session, principal.tenant_id, version, principal.actor)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _version_json(version, _overlay_repo(session, settings, principal.tenant_id))


def _version_id(ref: str) -> uuid.UUID | None:
    """`ref` as a version id: only the canonical form, so a 32-character sha prefix stays a sha."""
    if len(ref) != 36:
        return None
    try:
        return uuid.UUID(ref)
    except ValueError:
        return None


def version_by_ref(session: Session, tenant_id: str, ref: str) -> ConfigVersion:
    """A version by its id, or by its ref (`source_ref`; for GitHub the sha, and a prefix is enough)."""
    version_id = _version_id(ref)
    if version_id is not None:
        found = session.get(ConfigVersion, version_id)
        if found is None or found.tenant_id != tenant_id:
            raise HTTPException(404, "no such config version")
        return found
    matches = session.scalars(
        select(ConfigVersion).where(
            ConfigVersion.tenant_id == tenant_id,
            ConfigVersion.source_ref.startswith(ref, autoescape=True),
        )
    ).all()
    if not matches:
        raise HTTPException(404, "no such config version")
    # With an overlay, one config sha is in several versions ("<sha>+<overlay>"); the full key is exact.
    exact = [v for v in matches if v.source_ref == ref]
    if len(exact) == 1:
        return exact[0]
    if len(matches) > 1:
        raise HTTPException(409, "ambiguous ref, give more characters or the version id")
    return matches[0]
