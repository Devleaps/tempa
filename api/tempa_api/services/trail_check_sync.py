"""The job that keeps the decision trail check of a tenant's pull requests up to date on its Git host
(docs/trail-check.md).

It polls: every `TEMPA_TRAIL_CHECK_SECONDS` it asks the host for the open pull requests of the repos where the
check applies, so an installation that nothing outside can reach works too. A service hook only makes the next
look come sooner (`look_now`); nothing it says is used, so a repeated, late or false one changes nothing.

Every look judges every open pull request again, so a late upload, a declaration or a changed setting shows
without an event. A status is posted only when it changed, for the iteration whose commits were judged.

No transaction is open while the host is asked. One replica works on a connection at a time (`running_until`,
which a replica that died leaves to run out).
"""

import asyncio
import logging
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tempa_api import providers
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import GitConnection, Tenant, TrailCheckPull, TrailCheckRepo
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.profile.resolver import UserContext, resolve_node
from tempa_api.secret_store import KekProvider, kek_provider
from tempa_api.services import rollout_state, tenant_secrets, trail_check
from tempa_api.services.config import live_model
from tempa_api.services.git_hosts import (
    AzureDevOps,
    CheckStatus,
    GitHost,
    HostError,
    HostPull,
    HostRepo,
    NotAllowed,
    NotOnHost,
)
from tempa_api.services.profiles import apply_plan, resolve_picked
from tempa_api.services.trail_check import Value

log = logging.getLogger(__name__)

SETTING = "decision_trail_check"
ORGANIZATION = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")
SECRET_KIND = "pull_request_token"
LEASE = timedelta(minutes=10)
"""How long a connection stays with the replica that works on it, renewed at every pull request."""
REFRESH = timedelta(minutes=5)
"""How old a pull request's commits may be when the host's list shows no new one."""
REQUIRED_EVERY = timedelta(hours=1)
FIRST_BACKOFF = timedelta(minutes=1)
MAX_BACKOFF = timedelta(hours=1)
TICK_SECONDS = 15.0

HostFactory = Callable[[str, str, str], GitHost]
"""(kind, organization, token) → the host."""


def host_for(kind: str, organization: str, token: str) -> GitHost:
    return AzureDevOps(organization, token)


def secret_name(organization: str) -> str:
    return f"{SECRET_KIND}:{organization}"


def utc_now() -> datetime:
    return datetime.now(UTC)


# --- where the check applies --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """What the config says for a repo: its node, the setting's value and the node that set it."""

    node: str
    value: Value
    set_by: str | None


class Rules:
    """The setting per repo, for a repo that a node registers and keeps the trail of. Nobody's roles count:
    a pull request has no caller. One look's worth: the config is read once."""

    def __init__(self, session: Session, settings: Settings, tenant: str, now: datetime) -> None:
        self._read = (session, settings, tenant, now)
        self._live = live_model(session, tenant)
        self._state = rollout_state.load(session, tenant)
        self._nodes: dict[str, Rule | None] = {}

    def of(self, repo: str) -> Rule | None:
        if self._live is None:
            return None
        node, matched_by = resolve_node(self._live[1], UserContext(), repo)
        if matched_by != "repo":
            return None
        if node.id not in self._nodes:
            self._nodes[node.id] = self._resolve(node.id, repo)
        return self._nodes[node.id]

    def _resolve(self, node: str, repo: str) -> Rule | None:
        assert self._live is not None
        session, settings, tenant, now = self._read
        picked = rollout_state.pick(self._state, self._live, node)
        profile = resolve_picked(picked, node, user=UserContext(), repo=repo, now=now, killed=frozenset())
        found = apply_plan(session, settings, tenant, profile).settings
        trail, check = found.get(providers.DECISION_TRAIL), found.get(SETTING)
        if trail is None or trail.value is not True or check is None:
            return None
        return Rule(node, check.value, check.why.node if check.why else None)


# --- one look at one connection -----------------------------------------------------------------------------


class Look:
    """One look at the pull requests of a connection, in a session bound to its tenant."""

    def __init__(
        self,
        session: Session,
        settings: Settings,
        connection: GitConnection,
        host: GitHost,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.session = session
        self.settings = settings
        self.connection = connection
        self.host = host
        self.clock = clock
        self.tenant = connection.tenant_id
        self.rules = Rules(session, settings, self.tenant, clock())
        self.refused: NotAllowed | None = None

    def run(self) -> None:
        self.session.commit()
        repos = self.host.repos()
        governed = [(repo, rule) for repo in repos if (rule := self.rules.of(repo.key)) is not None]
        self._store_repos(governed)
        watched = {repo.id: (repo, rule) for repo, rule in governed if rule.value != "off"}
        seen: set[uuid.UUID] = set()
        for pull in list(self.host.open_pulls([repo for repo, _ in watched.values()])):
            repo, rule = watched[pull.repo_id]
            row = self._pull(repo, rule, pull)
            seen.add(row.id)
            with self._where_allowed(repo.key):
                self._check(row, repo, rule, pull.head_sha)
        for row in self._open():
            if row.id not in seen:
                with self._where_allowed(row.repo):
                    self._left(row)
        for repo, _ in watched.values():
            with self._where_allowed(repo.key):
                self._look_at_policy(repo)
        if self.refused is not None:
            raise self.refused

    @contextmanager
    def _where_allowed(self, repo: str) -> Iterator[None]:
        """A repo where the token may not do something does not hold up the others; the look still fails, and
        says where."""
        try:
            yield
        except NotAllowed as exc:
            self.refused = self.refused or NotAllowed(f"{repo}: {exc}")

    def _commit(self) -> None:
        self.connection.running_until = self.clock() + LEASE
        self.session.commit()

    def _store_repos(self, governed: list[tuple[HostRepo, Rule]]) -> None:
        """Remember the repos where the check applies, and forget the others."""
        query = select(TrailCheckRepo).where(TrailCheckRepo.connection_id == self.connection.id)
        known = {row.host_id: row for row in self.session.scalars(query)}
        for repo, rule in governed:
            row = known.pop(repo.id, None)
            if row is None:
                row = TrailCheckRepo(tenant_id=self.tenant, connection_id=self.connection.id, host_id=repo.id)
                self.session.add(row)
            if row.default_branch != repo.default_branch:
                row.required_checked_at = None
            row.repo, row.default_branch = repo.key, repo.default_branch
            row.node, row.value, row.set_by = rule.node, rule.value, rule.set_by
            row.seen_at = self.clock()
        for gone in known.values():
            self.session.delete(gone)
        self._commit()

    def _open(self) -> list[TrailCheckPull]:
        query = select(TrailCheckPull).where(
            TrailCheckPull.connection_id == self.connection.id, TrailCheckPull.status == "open"
        )
        return list(self.session.scalars(query))

    def _pull(self, repo: HostRepo, rule: Rule, pull: HostPull) -> TrailCheckPull:
        row = self.session.scalar(
            select(TrailCheckPull).where(
                TrailCheckPull.tenant_id == self.tenant,
                TrailCheckPull.repo == repo.key,
                TrailCheckPull.number == pull.number,
            )
        )
        if row is None:
            row = TrailCheckPull(
                id=uuid.uuid4(), tenant_id=self.tenant, repo=repo.key, number=pull.number, commits=[]
            )
            self.session.add(row)
        row.connection_id, row.host_repo = self.connection.id, asdict(repo)
        row.url, row.base, row.node = pull.url, pull.base, rule.node
        row.status, row.closed_at, row.bypassed = "open", None, None
        row.checked_at = self.clock()
        self._commit()
        return row

    def _check(self, row: TrailCheckPull, repo: HostRepo, rule: Rule, head: str | None) -> None:
        try:
            if self._refresh(row, repo, head):
                self._say(row, repo, rule)
        except NotOnHost:
            log.info("trail check: %s pull request %s is not there any more", row.repo, row.number)

    def _refresh(self, row: TrailCheckPull, repo: HostRepo, head: str | None) -> bool:
        """Read the commits when there may be new ones. False when there is nothing to judge yet."""
        now = self.clock()
        current = row.refreshed_at is not None and now - row.refreshed_at < REFRESH
        if current and head == row.head_sha:
            return True
        found = self.host.head(repo, row.number)
        if found is None:
            return False  # it changes right now: the next look sees it
        if found.sha != row.head_sha:
            row.head_seen_at = now
        row.head_sha, row.iteration = found.sha, found.iteration
        row.commits, row.truncated = list(found.commits), found.truncated
        row.refreshed_at = now
        self._commit()
        return True

    def _say(self, row: TrailCheckPull, repo: HostRepo, rule: Rule) -> None:
        """Judge, keep what the check says, and post it when the host does not show it yet."""
        now = self.clock()
        said = trail_check.judge(self.session, row, rule.value, now)
        trail_check.record(self.session, row, said, rule.value, rule.set_by, now)
        self._commit()
        self._post(row, repo, CheckStatus(said.state, said.description, self._page(row)))

    def _page(self, row: TrailCheckPull) -> str:
        return f"{self.settings.web_url.rstrip('/')}/checks/{row.id}"

    def _post(self, row: TrailCheckPull, repo: HostRepo, status: CheckStatus) -> None:
        if row.iteration is None:
            return
        shown = f"{row.iteration} {status.state} {status.description}"
        if row.posted == shown:
            return
        self.host.post(repo, row.number, row.iteration, status)
        row.posted = shown
        self._commit()

    def _left(self, row: TrailCheckPull) -> None:
        """A pull request that is no longer in the list: merged, abandoned, or in a repo without the check."""
        repo = HostRepo(**row.host_repo)
        rule = self.rules.of(repo.key)
        self._commit()
        try:
            pull = self.host.pull(repo, row.number)
        except NotOnHost:
            pull = None
        if pull is not None and pull.status == "open":
            if rule is None or rule.value == "off":
                self._turned_off(row, repo, rule)
            return
        row.status = pull.status if pull else "abandoned"
        row.closed_at = (pull.closed_at if pull else None) or self.clock()
        row.bypassed = pull.bypassed if pull else None
        row.checked_at = self.clock()
        if pull and pull.status == "merged" and rule is not None and rule.value != "off":
            self._merged(row, repo, rule)
        self._commit()

    def _merged(self, row: TrailCheckPull, repo: HostRepo, rule: Rule) -> None:
        """What was merged may be newer than what was judged last."""
        try:
            found = self.host.head(repo, row.number)
        except NotOnHost:
            found = None
        if found is not None:
            if found.sha != row.head_sha:
                row.head_seen_at = self.clock()
            row.head_sha, row.iteration = found.sha, found.iteration
            row.commits, row.truncated = list(found.commits), found.truncated
        if row.head_sha is None:
            return
        said = trail_check.judge(self.session, row, rule.value, self.clock())
        result = trail_check.record(self.session, row, said, rule.value, rule.set_by, self.clock())
        trail_check.audit_merge(self.session, row, result)

    def _turned_off(self, row: TrailCheckPull, repo: HostRepo, rule: Rule | None) -> None:
        """The check no longer applies: take back what it said, so nothing waits for it."""
        if row.posted:
            said = trail_check.verdict("off", {})
            if row.head_sha and rule is not None:
                trail_check.record(self.session, row, said, "off", rule.set_by, self.clock())
            self._post(row, repo, CheckStatus("off", said.description, self._page(row)))
        row.status, row.checked_at = "off", self.clock()
        self._commit()

    def _look_at_policy(self, repo: HostRepo) -> None:
        """Now and then: does the host require the status on the default branch?"""
        row = self.session.scalar(
            select(TrailCheckRepo).where(
                TrailCheckRepo.connection_id == self.connection.id, TrailCheckRepo.host_id == repo.id
            )
        )
        now = self.clock()
        if row is None or repo.default_branch is None:
            return
        if row.required_checked_at is not None and now - row.required_checked_at < REQUIRED_EVERY:
            return
        self._commit()
        try:
            row.required = self.host.required(repo, repo.default_branch)
        except NotOnHost:
            row.required = None
        row.required_checked_at = now
        self._commit()


# --- the job ------------------------------------------------------------------------------------------------


def backoff(failures: int) -> timedelta:
    factor: int = 2 ** min(max(failures - 1, 0), 10)
    return min(FIRST_BACKOFF * factor, MAX_BACKOFF)


def _claim(session: Session, connection_id: uuid.UUID, now: datetime) -> GitConnection | None:
    """Take the connection for this replica, when it is due and nobody has it. Commits."""
    row = session.scalar(
        select(GitConnection)
        .where(
            GitConnection.id == connection_id,
            GitConnection.enabled,
            or_(GitConnection.running_until.is_(None), GitConnection.running_until < now),
            or_(GitConnection.next_attempt_at.is_(None), GitConnection.next_attempt_at <= now),
        )
        .with_for_update(skip_locked=True)
    )
    if row is not None:
        row.running_until = now + LEASE
    session.commit()
    return row


def _finish(
    session: Session,
    row: GitConnection,
    was: datetime | None,
    error: HostError | None,
    now: datetime,
    every: timedelta,
) -> None:
    """Give the connection back, and say when it is due again."""
    session.rollback()
    session.refresh(row)
    row.running_until = None
    if error is not None:
        row.failures += 1
        row.last_error = str(error)
        wait = timedelta(seconds=error.retry_after) if error.retry_after is not None else timedelta()
        row.next_attempt_at = now + max(wait, backoff(row.failures))
    else:
        row.failures, row.last_error, row.last_success_at = 0, None, now
        if row.next_attempt_at == was:  # else a service hook asked for another look meanwhile
            row.next_attempt_at = now + every
    session.commit()


def look(
    session: Session,
    settings: Settings,
    kek: KekProvider | None,
    connection_id: uuid.UUID,
    make: HostFactory = host_for,
    clock: Callable[[], datetime] = utc_now,
) -> str | None:
    """One look at a connection that is due, in a session bound to its tenant. Returns the error, if any."""
    row = _claim(session, connection_id, clock())
    if row is None:
        return None
    was = row.next_attempt_at
    error: HostError | None = None
    try:
        name = secret_name(row.organization)
        token = tenant_secrets.reveal(session, kek, row.tenant_id, name)
        if token is None:
            raise HostError(f"the secret {name} is not set (or the secret store is off)")
        Look(session, settings, row, make(row.kind, row.organization, token.decode()), clock).run()
    except HostError as exc:
        error = exc
    except Exception as exc:  # the next look waits, like after any failure, and the other tenants get theirs
        log.exception("decision trail check of connection %s", connection_id)
        error = HostError(f"the check stopped unexpectedly ({type(exc).__name__})")
    every = timedelta(seconds=settings.trail_check_seconds)
    _finish(session, row, was, error, clock(), every)
    return str(error) if error else None


def due(session: Session, now: datetime) -> list[tuple[str, uuid.UUID]]:
    """Every tenant's connections that are due (ids only)."""
    with system_context(session, "decision trail check: connections that are due"):
        rows = session.execute(
            select(GitConnection.tenant_id, GitConnection.id)
            .join(Tenant, Tenant.id == GitConnection.tenant_id)
            .where(
                GitConnection.enabled,
                Tenant.status != "deleting",
                or_(GitConnection.next_attempt_at.is_(None), GitConnection.next_attempt_at <= now),
            )
            .order_by(GitConnection.next_attempt_at.nulls_first())
        )
        return [(tenant, key) for tenant, key in rows]


def look_everywhere(settings: Settings, make: HostFactory = host_for, tenant: str | None = None) -> None:
    """Every connection that is due (of one tenant), each in a session of its own."""
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    kek = kek_provider(settings)
    with factory() as session:
        found = due(session, utc_now())
        session.commit()
    for owner, connection_id in found:
        if tenant is not None and owner != tenant:
            continue
        with factory() as session:
            bind_tenant(session, owner)
            try:
                error = look(session, settings, kek, connection_id, make)
            except SQLAlchemyError:
                session.rollback()
                log.warning("decision trail check of tenant %s failed", owner, exc_info=True)
                continue
        if error:
            log.warning("decision trail check of tenant %s failed: %s", owner, error)


def look_now(session: Session, tenant: str, now: datetime) -> None:
    """Make the tenant's connections due, unless they wait because of a failure. Commits."""
    session.execute(
        update(GitConnection)
        .where(GitConnection.tenant_id == tenant, GitConnection.failures == 0)
        .values(next_attempt_at=now)
    )
    session.commit()


async def check_loop(settings: Settings, first_delay: float = 20.0) -> None:
    await asyncio.sleep(first_delay)
    while True:
        try:
            await asyncio.to_thread(look_everywhere, settings)
        except Exception:
            log.exception("decision trail check failed")
        await asyncio.sleep(min(TICK_SECONDS, float(settings.trail_check_seconds)))


# --- the connections ----------------------------------------------------------------------------------------


def connection_json(row: GitConnection, secrets: set[str]) -> dict[str, Any]:
    name = secret_name(row.organization)
    return {
        "id": str(row.id),
        "kind": row.kind,
        "organization": row.organization,
        "enabled": row.enabled,
        "secret_name": name,
        "has_secret": name in secrets,
        "failures": row.failures,
        "last_error": row.last_error,
        "last_success_at": row.last_success_at.isoformat() if row.last_success_at else None,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat(),
    }


def repo_json(row: TrailCheckRepo) -> dict[str, Any]:
    return {
        "repo": row.repo,
        "node": row.node,
        "value": row.value,
        "set_by": row.set_by,
        "default_branch": row.default_branch,
        "required": row.required,
        "not_enforced": row.value == "block" and row.required is False,
    }
