"""Config versions: one publishing pipeline for every source, the GitHub sync as one of them, and rollback.

The pipeline (`publish_bundle`, TEMPA-078): a bundle (the config tree, `services/config_store.py`) is stored
in the tenant's config store, written to a scratch folder and validated there by the unchanged validator,
recorded as a config version (`invalid` with its issues, or `live`), and when valid made live: the tree is
synced and profiles resolve from the new snapshot. GitHub (`ingest`, `catch_up`, `ingest_push`) downloads a
commit, turns it into a bundle and goes through the same pipeline; an upload, a UI publish or MCP
(TEMPA-082/084, TEMPA-E8) call `publish_bundle` with their own `Origin`.
"""

import logging
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import Asset, Assignment, ConfigBundle, ConfigRollout, ConfigVersion, Node
from tempa_api.services import config_store, git_url, policy_modules
from tempa_api.services.config import live_version, model_of
from tempa_api.services.config_store import Bundle, BundleError
from tempa_api.services.git_client import Credentials, GitClient, GitConnection
from tempa_api.services.github import ConfigSource, StatusState
from tempa_api.services.sync_status import failure
from tempa_api.services.tenant_settings import ConfigSourceSettings, GitSourceSettings
from tempa_api.services.tree import sync_tree
from tempa_api.services.users import ensure_tenant
from tempa_config import Issue, load_and_validate
from tempa_config.model import ConfigModel
from tempa_config.overlay import apply_overlay, relabel

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestResult:
    version: ConfigVersion
    published: bool
    issues: list[Issue]


Validator = Callable[[Path], tuple[ConfigModel | None, list[Issue]]]
"""Validates a config tree on disk: `load_and_validate`, or the GitHub overlay's variant of it."""


@dataclass(frozen=True)
class Origin:
    """Where a version comes from, and who brought it in."""

    source: str
    """github, git, upload, ui, mcp or import (`db.models.CONFIG_SOURCES`)."""
    ref: str
    """The version's name in its source (the git key, an upload or draft id), unique per tenant and source."""
    actor: str
    """For the audit log and `created_by`: `github:<pusher>`, `tempa:catch-up`, a person's e-mail."""
    channel: str | None = None
    """The audit channel; None: the request's own."""
    git_sha: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)
    """Extra audit details (the repo and overlay for GitHub)."""


def find_version(session: Session, tenant_id: str, source: str, ref: str) -> ConfigVersion | None:
    return session.scalar(
        select(ConfigVersion).where(
            ConfigVersion.tenant_id == tenant_id,
            ConfigVersion.source == source,
            ConfigVersion.source_ref == ref,
        )
    )


def _known(version: ConfigVersion | None, revalidate: bool) -> bool:
    """A version whose outcome is final: anything but `pending`, and `invalid` only without `revalidate`."""
    return (
        version is not None
        and version.status != "pending"
        and not (revalidate and version.status == "invalid")
    )


def publish_bundle(
    session: Session,
    tenant_id: str,
    bundle: Bundle | BundleError,
    origin: Origin,
    *,
    validate: Validator = load_and_validate,
    revalidate: bool = False,
    live: bool = True,
) -> IngestResult:
    """The publishing pipeline: store `bundle` in `tenant_id`'s config store, validate it, record the version
    and make it live when valid. Commits. The config's tenant id must be `tenant_id`.

    A `BundleError` (a tree that cannot be stored: too large, a bad path) is recorded as an `invalid` version
    without a bundle. A version that exists already for the origin keeps its outcome (a redelivered webhook),
    except an `invalid` one with `revalidate`.

    `live=False` stages it instead (TEMPA-091, `services/rollouts.py`): a valid tree is recorded as a `valid`
    version with its snapshot and policy module, not made live, not audited and **not committed**, so the
    caller records the rollout in the same transaction (`published` is False). An invalid tree is rejected
    and committed as always.
    """
    ensure_tenant(session, tenant_id)
    existing = find_version(session, tenant_id, origin.source, origin.ref)
    if existing is not None and _known(existing, revalidate):
        return IngestResult(existing, existing.status in ("live", "superseded"), [])

    stored: ConfigBundle | None = None
    model: ConfigModel | None = None
    if isinstance(bundle, BundleError):
        issues = [Issue("(bundle)", None, str(bundle))]
    else:
        stored = config_store.save(session, tenant_id, bundle, origin.actor)
        with tempfile.TemporaryDirectory(prefix="tempa-bundle-") as tmp:
            root = Path(tmp) / "config"
            root.mkdir()
            config_store.materialise(bundle, root)
            model, issues = validate(root)
    if model is not None and model.tenant.id != tenant_id:
        issues.append(Issue("tenant.yaml", None, f"tenant id must be '{tenant_id}' for this config"))
        model = None

    version = existing or ConfigVersion(
        tenant_id=tenant_id,
        source=origin.source,
        source_ref=origin.ref,
        git_sha=origin.git_sha,
        created_by=origin.actor,
    )
    version.bundle_id = stored.id if stored is not None else None
    version.validated_at = datetime.now(UTC)
    version.errors = [
        {"file": i.file, "line": i.line, "message": i.message, "level": i.level} for i in issues
    ]
    session.add(version)
    where = {"source": origin.source, **origin.details, "bundle": version.bundle_id}

    if model is None:
        version.status = "invalid"
        session.flush()
        audit.record(
            session,
            tenant_id=tenant_id,
            actor=origin.actor,
            action=audit.Action.CONFIG_REJECTED,
            target=origin.ref,
            channel=origin.channel,
            details=where | {"errors": len([i for i in issues if i.level == "error"])},
        )
        session.commit()
        return IngestResult(version, False, issues)

    version.snapshot = model.model_dump(mode="json")
    session.flush()
    if not live:
        version.status = "valid"
        session.flush()
        _build_policy_module(session, tenant_id, model)
        return IngestResult(version, False, issues)
    previous = _make_live(session, version, model, origin.actor)
    _store_catalogue(session, version, model)
    _build_policy_module(session, tenant_id, model)
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=origin.actor,
        action=audit.Action.CONFIG_PUBLISH,
        target=origin.ref,
        channel=origin.channel,
        details=where
        | {
            "previous": previous.source_ref if previous else None,
            # Nodes allowed to show people by name on the work board (TEMPA-035), with their approval.
            "work_board_named": _work_board_named(model),
        },
    )
    session.commit()
    return IngestResult(version, True, issues)


# Postgres advisory lock key (with the tenant's hash): one catch-up per tenant at a time across replicas.
CATCH_UP_LOCK = 0x7E3A_C0F1


def version_key(sha: str, overlay_sha: str | None) -> str:
    """The config version's id: the config repo's sha, plus the overlay's (short) sha when there is one."""
    return sha if overlay_sha is None else f"{sha}+{overlay_sha[:12]}"


def _catch_up_lock(session: Session, tenant_id: str) -> bool:
    """One catch-up per tenant at a time across replicas (until the transaction ends); False: another has
    it."""
    return session.get_bind().dialect.name != "postgresql" or bool(
        session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key, hashtext(:tenant))"),
            {"key": CATCH_UP_LOCK, "tenant": tenant_id},
        )
    )


def sync_git(
    session: Session,
    client: GitClient,
    origin: GitSourceSettings,
    credentials: Credentials,
    *,
    tenant_id: str,
    known_hosts: Sequence[str] = (),
    pinned: Callable[[tuple[str, ...]], None] | None = None,
    actor: str = "tempa:catch-up",
    channel: str = "catch-up",
    revalidate: bool = False,
) -> IngestResult | None:
    """Publish the head of a `git` source's branch (TEMPA-079), when Tempa has no version of that commit yet.

    Reads the head with `git ls-remote` first, so a poll that finds nothing new fetches nothing. `pinned` gets
    the server's SSH host keys when they differ from `known_hosts` (a first connection), also when the sync
    then fails, so the caller can store them. None when the head is known or another replica is on it; a
    `GitError` when the repo cannot be read. The version's ref is the commit sha.
    """
    url = git_url.parse(origin.url)
    connection: GitConnection | None = None
    try:
        with client.connect(url, credentials, known_hosts) as git:
            connection = git
            head = git.head(origin.branch)
            if _known(find_version(session, tenant_id, "git", head), revalidate):
                return None
            if not _catch_up_lock(session, tenant_id):
                return None
            fetched = git.fetch(origin.branch, origin.path)
    finally:
        if pinned is not None and connection is not None and connection.known_hosts != tuple(known_hosts):
            pinned(connection.known_hosts)
    return publish_bundle(
        session,
        tenant_id,
        fetched.bundle,
        Origin(
            source="git",
            ref=fetched.sha,
            actor=actor,
            channel=channel,
            details={"host": url.host or None, "branch": origin.branch, "path": origin.path or None},
        ),
        revalidate=revalidate,
    )


def heads(origin: ConfigSourceSettings, source: ConfigSource) -> tuple[str, str | None]:
    sha = source.head(origin.repo, origin.branch)
    overlay = origin.overlay_repo
    return sha, source.head(overlay, origin.overlay_branch) if overlay else None


def catch_up(
    session: Session,
    settings: Settings,
    source: ConfigSource,
    origin: ConfigSourceSettings,
    *,
    tenant_id: str,
    revalidate: bool = False,
) -> IngestResult | None:
    """Ingest the head of `tenant_id`'s config source (`origin`) when no webhook brought it in (missed, or
    sent before Tempa was up).

    `revalidate` (at startup) also retries a head an earlier version rejected: a newer tempa-api may know a
    setting the old validator did not. None when the head is already known or another replica is on it.
    """
    sha, overlay_sha = heads(origin, source)
    if _known(find_version(session, tenant_id, "github", version_key(sha, overlay_sha)), revalidate):
        return None
    if not _catch_up_lock(session, tenant_id):
        return None
    return ingest(
        session,
        settings,
        source,
        origin.repo,
        sha,
        "tempa:catch-up",
        channel="catch-up",
        overlay_repo=origin.overlay_repo,
        overlay_branch=origin.overlay_branch,
        overlay_sha=overlay_sha,
        revalidate=revalidate,
        tenant_id=tenant_id,
    )


def ingest_push(
    session: Session,
    settings: Settings,
    source: ConfigSource,
    origin: ConfigSourceSettings,
    repo: str,
    sha: str,
    actor: str,
    *,
    tenant_id: str,
) -> IngestResult:
    """A push to `tenant_id`'s config repo or overlay (`origin`): publish it with the other repo's head."""
    overlay_sha: str | None = None
    if origin.overlay_repo and repo.lower() == origin.overlay_repo.lower():
        repo, overlay_sha = origin.repo, sha
        sha = source.head(origin.repo, origin.branch)
    elif origin.overlay_repo:
        overlay_sha = source.head(origin.overlay_repo, origin.overlay_branch)
    return ingest(
        session,
        settings,
        source,
        repo,
        sha,
        actor,
        tenant_id=tenant_id,
        overlay_repo=origin.overlay_repo,
        overlay_branch=origin.overlay_branch,
        overlay_sha=overlay_sha,
    )


def ingest(
    session: Session,
    settings: Settings,
    source: ConfigSource,
    repo: str,
    sha: str,
    actor: str,
    channel: str = "webhook",
    *,
    tenant_id: str,
    overlay_repo: str | None = None,
    overlay_branch: str = "main",
    overlay_sha: str | None = None,
    revalidate: bool = False,
) -> IngestResult:
    """Pull `repo` at `sha` (plus `overlay_repo` at `overlay_sha`), validate, and make it live in `tenant_id`
    when valid. Reports a commit status either way, on both commits. The config's tenant id must match.

    An `invalid` version is validated again only with `revalidate`; any other known outcome is kept.
    """
    ensure_tenant(session, tenant_id)
    key = version_key(sha, overlay_sha)
    existing = find_version(session, tenant_id, "github", key)
    if existing is not None and _known(existing, revalidate):
        # Redelivered webhook: the outcome is already known.
        return IngestResult(existing, existing.status in ("live", "superseded"), [])

    overlay = overlay_repo if overlay_sha is not None else None
    status_url = f"{settings.public_url.rstrip('/')}/v1/config/versions/{key}"

    def set_status(state: StatusState, description: str) -> None:
        for target, commit in ((repo, sha), (overlay, overlay_sha)):
            if target is None or commit is None:
                continue
            try:
                source.set_status(target, commit, state, description, status_url)
            except Exception as exc:  # noqa: BLE001 - a status is a courtesy, the publish goes on
                # A tenant's own token may read the repo without the commit status permission (TEMPA-079).
                log.warning(
                    "config: no %s commit status on %s@%s (%s)", state, target, commit[:12], failure(exc)
                )

    set_status("pending", "Tempa is validating this config")
    validate: Validator = load_and_validate
    with tempfile.TemporaryDirectory(prefix="tempa-config-") as tmp:
        root, overlay_root = Path(tmp) / "config", Path(tmp) / "overlay"
        root.mkdir()
        source.fetch(repo, sha, root)
        if overlay is not None and overlay_sha is not None:
            overlay_root.mkdir()
            source.fetch(overlay, overlay_sha, overlay_root)
            # The bundle is the merged tree: what was validated and goes live (docs/config.md, "Overlay").
            validate = _overlay_validator(root, overlay_root, overlay, overlay_branch)
        bundle: Bundle | BundleError
        try:
            bundle = config_store.bundle_from_dir(root)
        except BundleError as exc:
            bundle = exc
    origin = Origin(
        source="github",
        ref=key,
        actor=actor,
        channel=channel,
        git_sha=key,
        details={"repo": repo, "overlay": overlay},
    )
    result = publish_bundle(session, tenant_id, bundle, origin, validate=validate, revalidate=revalidate)
    if result.published:
        warnings = [str(i) for i in result.issues if i.level == "warning"]
        description = "Published as the live Tempa config"
        if warnings:
            # For example a bundle OPA cannot build to WebAssembly (TEMPA-123): live, no local evaluation.
            noun = "warning" if len(warnings) == 1 else "warnings"
            description = f"{description}, {len(warnings)} {noun}: {warnings[0]}"
        set_status("success", _status_text(description))
    else:
        first = next((str(i) for i in result.issues if i.level == "error"), "invalid config")
        errors = sum(1 for i in result.issues if i.level == "error")
        set_status("failure", f"{errors} error(s), previous version stays live: {first}")
    return result


STATUS_TEXT_MAX = 140
"""GitHub rejects a commit status description longer than this."""


def _status_text(text: str) -> str:
    return text if len(text) <= STATUS_TEXT_MAX else text[: STATUS_TEXT_MAX - 1] + "…"


def _overlay_validator(root: Path, overlay_root: Path, overlay: str, branch: str) -> Validator:
    """Merge the overlay's node files into `root` (the config repo's tree), and validate the merged tree with
    the issues in overlay files named after the overlay repo and overlay nodes linking to it. When the overlay
    itself is wrong (a file outside `nodes/`, or one the config repo has), nothing is merged and the version
    is invalid with those issues."""
    added, overlay_issues = apply_overlay(root, overlay_root, overlay)
    if overlay_issues:
        return lambda _tree: (None, list(overlay_issues))

    def validate(tree: Path) -> tuple[ConfigModel | None, list[Issue]]:
        model, issues = load_and_validate(tree)
        if model is not None:
            _point_at_overlay(model, added, overlay, branch)
        return model, relabel(issues, added, overlay)

    return validate


def _point_at_overlay(model: ConfigModel, added: set[str], overlay: str, branch: str) -> None:
    """Nodes from the overlay link to their file in the overlay repo, not to a path the config repo lacks."""
    for node in model.nodes.values():
        if node.source in added:
            node.source = f"https://github.com/{overlay}/blob/{branch}/{node.source}"


def _work_board_named(model: ConfigModel) -> list[dict[str, str]]:
    named = []
    for node in model.nodes.values():
        setting = node.settings.get("work_board")
        value = getattr(setting, "value", None)
        if isinstance(value, dict) and value.get("visibility") == "named":
            named.append({"node": node.id, "approved_ref": str(value.get("approved_ref", ""))})
    return named


def rollback(
    session: Session, tenant_id: str, target: ConfigVersion, actor: str, channel: str | None = None
) -> None:
    if target.status not in ("live", "superseded") or target.snapshot is None:
        raise ValueError(f"version {target.source_ref} was never published")
    previous = _make_live(session, target, model_of(target), actor)
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_ROLLBACK,
        target=target.source_ref,
        channel=channel,
        details={
            "previous": previous.source_ref if previous else None,
            "source": target.source,
            "version": str(target.id),
        },
    )
    session.commit()


def make_live(
    session: Session, version: ConfigVersion, model: ConfigModel, actor: str
) -> ConfigVersion | None:
    """Make a validated version the live one (a staged rollout's promotion, TEMPA-091): the tree, the live
    pointer and the version's catalogue. The previous live version, or None. Does not commit or audit."""
    previous = _make_live(session, version, model, actor)
    _store_catalogue(session, version, model)
    return previous


def _make_live(
    session: Session, version: ConfigVersion, model: ConfigModel, actor: str
) -> ConfigVersion | None:
    tenant = ensure_tenant(session, version.tenant_id)
    _end_superseded_rollout(session, version, actor)
    previous = live_version(session, version.tenant_id)
    session.execute(
        update(ConfigVersion)
        .where(ConfigVersion.tenant_id == version.tenant_id, ConfigVersion.status == "live")
        .values(status="superseded")
    )
    version.status = "live"
    version.published_at = datetime.now(UTC)
    sync_tree(session, model)
    tenant.live_config_version_id = version.id
    session.flush()
    return previous if previous is not None and previous.id != version.id else None


def _end_superseded_rollout(session: Session, version: ConfigVersion, actor: str) -> None:
    """Another version going live (a push, a rollback, a publish) ends a staged rollout of a different one
    (TEMPA-091): its canary nodes get the new live version like everyone, and the audit log says why."""
    rollout = session.scalar(
        select(ConfigRollout)
        .where(ConfigRollout.tenant_id == version.tenant_id, ConfigRollout.status == "active")
        .with_for_update()
    )
    if rollout is None or rollout.version_id == version.id:
        return
    rollout.status = "aborted"
    rollout.ended_at = datetime.now(UTC)
    rollout.ended_by = actor
    rollout.end_reason = f"superseded: version {version.source_ref} went live"
    audit.record(
        session,
        tenant_id=version.tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_ROLLOUT_ABORT,
        target=str(rollout.id),
        details={
            "reason": rollout.end_reason,
            "nodes": list(rollout.nodes),
            "superseded_by": str(version.id),
        },
    )


def _build_policy_module(session: Session, tenant_id: str, model: ConfigModel) -> None:
    """Compile the version's policies to WebAssembly now (TEMPA-123), so the first profile does not wait for
    it. Never stops a publish: a profile without a module makes the CLI ask /v1/decide."""
    try:
        with session.begin_nested():
            policy_modules.ensure(session, tenant_id, model.policies)
    except Exception:  # noqa: BLE001 - built again on first use
        log.exception("config: no policy module for %s", tenant_id)


def _store_catalogue(session: Session, version: ConfigVersion, model: ConfigModel) -> None:
    """Assets and per-node assignments of this version, for queries and the UI (tree already synced)."""
    for kind in ("standard", "skill", "command", "agent", "mcp", "bundle"):
        for name, item in model.assets_of(kind).items():
            session.add(
                Asset(
                    tenant_id=version.tenant_id,
                    config_version_id=version.id,
                    kind=kind,
                    name=name,
                    version=version.source_ref,
                    content_hash=item.content_hash,
                )
            )
    node_ids = {n.key: n.id for n in session.scalars(select(Node).where(Node.tenant_id == version.tenant_id))}
    for node in model.nodes.values():
        for key, setting in node.settings.items():
            session.add(
                Assignment(
                    config_version_id=version.id,
                    node_id=node_ids[node.id],
                    setting_key=key,
                    mode=setting.mode,
                    value=setting.model_dump(exclude={"mode"}),
                )
            )
    session.flush()
