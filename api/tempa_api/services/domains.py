"""Verified e-mail domains and joining a tenant by e-mail domain (TEMPA-065).

**Claiming and verifying.** A platform owner (`domain.manage`) adds a domain; Tempa gives it a random token,
the owner publishes a DNS TXT record `_tempa-verification.<domain>` with the value
`tempa-verification=<token>`, and a check (verify now, or the periodic recheck) looks it up:

- the record has the value: the domain is `verified`;
- the name has no TXT record, or none with the value: not verified (a verified domain becomes `lapsed`, and
  joining through it stops at once);
- the lookup failed (timeout, no answer from the resolvers): nothing changes. A failure never verifies; a
  verified domain whose checks keep failing lapses after `ERROR_GRACE` without a successful check.

A domain is verified by at most one tenant on the installation: a second tenant gets 409 when it claims or
verifies one another tenant holds (`verified_elsewhere`, a reviewed system-context lookup that answers yes or
no, backed by a partial unique index). Public mail domains (`PUBLIC_MAIL_DOMAINS`) cannot be claimed.

**Joining.** Each verified domain has a join policy: `off`, `join` (the person gets `developer` on the
domain's default node, as a manual role) or `approval` (a join request a member.write holder approves or
denies). It applies at sign-in (`services.accounts.sign_in`) to a person whose e-mail the login provider
verified (fail closed: an unverified e-mail never joins; Entra e-mails only with `xms_edov`, TEMPA-061), at a
verified domain of the tenant being signed into, who has no role in that tenant yet. It happens once per
person and tenant (a `join_requests` row), so a revoked role or a denied request is not undone by the next
sign-in. A Google login joins only when its `hd` claim (the Google Workspace domain managing the account) is
the domain (`domain_join_allowed`, TEMPA-062).
"""

import asyncio
import logging
import re
import secrets
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import dns.exception
import dns.resolver
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from tempa_api import audit
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import JoinRequest, Member, Node, TenantDomain, User
from tempa_api.db.rls import system_context
from tempa_api.services import notifications
from tempa_api.services.memberships import (
    Conflict,
    MembershipError,
    NotFound,
    add_manual,
    require_assign,
)
from tempa_api.services.tree import node_paths

log = logging.getLogger(__name__)

RECORD_PREFIX = "_tempa-verification"
VALUE_PREFIX = "tempa-verification="
JOIN_ROLE = "developer"
ERROR_GRACE = timedelta(days=7)
"""A verified domain whose checks only fail (no answer, timeouts) lapses this long after its last success."""
RECHECKER = "tempa (domain recheck)"
"""The actor of the periodic recheck in the audit log."""

PUBLIC_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "outlook.nl",
        "hotmail.com",
        "hotmail.nl",
        "hotmail.co.uk",
        "live.com",
        "live.nl",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "yahoo.com",
        "yahoo.co.uk",
        "ymail.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "pm.me",
        "gmx.com",
        "gmx.de",
        "gmx.net",
        "web.de",
        "mail.com",
        "zoho.com",
        "yandex.com",
        "yandex.ru",
        "mail.ru",
        "fastmail.com",
        "hey.com",
        "tutanota.com",
        "tuta.io",
        "qq.com",
        "163.com",
        "ziggo.nl",
        "kpnmail.nl",
        "planet.nl",
        "xs4all.nl",
    }
)
"""Domains anyone can get an address at: verifying one would let strangers join. Refused."""

LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class DomainError(MembershipError):
    """A request the domain rules refuse (422 unless a subclass says otherwise)."""


class DomainConflict(Conflict):
    pass


def now() -> datetime:
    return datetime.now(UTC)


def normalise_domain(value: str) -> str:
    """The domain as Tempa stores it: lower case, IDNA (punycode), no trailing dot. Refuses anything that is
    not a plain domain name, and public mail domains."""
    text = value.strip().lower().removeprefix("@").rstrip(".")
    if not text or len(text) > 253 or any(c in text for c in "@/:\\ \t"):
        raise DomainError(f"{value!r} is not a domain name")
    try:
        ascii_name = text.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise DomainError(f"{value!r} is not a domain name") from exc
    labels = ascii_name.split(".")
    if len(labels) < 2 or not all(LABEL.match(label) for label in labels) or labels[-1].isdigit():
        raise DomainError(f"{value!r} is not a domain name (for example acme.com)")
    if ascii_name in PUBLIC_MAIL_DOMAINS:
        raise DomainError(
            f"{ascii_name} is a public mail domain: anyone can have an address there, so it cannot be used "
            "to join a tenant. Invite those people instead."
        )
    return ascii_name


def email_domain(email: str) -> str | None:
    """The domain of an address, in the stored form, or None when it has none."""
    _, at, domain = email.strip().lower().rpartition("@")
    if not at or not domain:
        return None
    try:
        return domain.rstrip(".").encode("idna").decode("ascii")
    except UnicodeError:
        return None


def record_name(domain: str) -> str:
    return f"{RECORD_PREFIX}.{domain}"


def record_value(token: str) -> str:
    return f"{VALUE_PREFIX}{token}"


# --- DNS ----------------------------------------------------------------------------------------------------


class DnsMissing(Exception):
    """The name has no TXT record (NXDOMAIN or no answer): a definite no."""


class DnsFailure(Exception):
    """The lookup did not get an answer (timeout, no reachable resolver, SERVFAIL): unknown."""


class TxtLookup(Protocol):
    def txt(self, name: str) -> list[str]:
        """The TXT values at `name` (each record's strings joined). Raises DnsMissing or DnsFailure."""
        ...


class DnsPythonLookup:
    """TXT lookups with dnspython, with one overall timeout (`TEMPA_DNS_TIMEOUT_SECONDS`)."""

    def __init__(self, timeout: float, nameservers: Sequence[str] = ()) -> None:
        self.timeout = timeout
        self.nameservers = list(nameservers)

    def resolver(self) -> dns.resolver.Resolver:
        resolver = dns.resolver.Resolver(configure=not self.nameservers)
        if self.nameservers:
            resolver.nameservers = self.nameservers
        resolver.lifetime = self.timeout
        resolver.timeout = min(self.timeout, 2.0)
        return resolver

    def txt(self, name: str) -> list[str]:
        try:
            answer = self.resolver().resolve(name, "TXT", search=False)
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer) as exc:
            raise DnsMissing(name) from exc
        except dns.exception.Timeout as exc:
            raise DnsFailure(f"no answer within {self.timeout:g}s") from exc
        except dns.resolver.NoNameservers as exc:
            raise DnsFailure("no resolver answered (SERVFAIL)") from exc
        except dns.exception.DNSException as exc:
            raise DnsFailure(type(exc).__name__) from exc
        values: list[str] = []
        for record in answer:
            strings: Sequence[bytes] = getattr(record, "strings", ())
            values.append(b"".join(strings).decode("utf-8", "replace"))
        return values


def get_txt_lookup(settings: Settings) -> TxtLookup:
    return DnsPythonLookup(settings.dns_timeout_seconds, settings.dns_nameservers)


CheckResult = Literal["match", "mismatch", "missing", "error"]


@dataclass(frozen=True)
class Check:
    result: CheckResult
    detail: str

    @property
    def found(self) -> bool:
        return self.result == "match"

    @property
    def definite(self) -> bool:
        """The answer says the record is not there (as opposed to: no answer)."""
        return self.result in ("mismatch", "missing")

    def json(self) -> dict[str, str]:
        return {"result": self.result, "detail": self.detail}


def check_txt(lookup: TxtLookup, domain: str, token: str) -> Check:
    """Look for the verification record of `domain` with `token`."""
    name, expected = record_name(domain), record_value(token)
    try:
        values = lookup.txt(name)
    except DnsMissing:
        return Check("missing", f"{name} has no TXT record")
    except DnsFailure as exc:
        return Check("error", f"the DNS lookup of {name} failed: {exc}")
    if any(v.strip() == expected for v in values):
        return Check("match", f"{name} has the verification value")
    return Check(
        "mismatch",
        f"{name} has {len(values)} TXT value{'s' if len(values) != 1 else ''}, none of them {expected}",
    )


# --- reading ------------------------------------------------------------------------------------------------


def domain_json(row: TenantDomain, node_key: str | None) -> dict[str, Any]:
    return {
        "domain": row.domain,
        "status": row.status,
        "join_policy": row.join_policy,
        "default_node": node_key,
        "record": {"type": "TXT", "name": record_name(row.domain), "value": record_value(row.token)},
        "verified_at": row.verified_at.isoformat() if row.verified_at else None,
        "checked_at": row.checked_at.isoformat() if row.checked_at else None,
        "check_error": row.check_error,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def node_keys(session: Session, tenant_id: str) -> dict[uuid.UUID, str]:
    return {
        row.id: row.key
        for row in session.execute(select(Node.id, Node.key).where(Node.tenant_id == tenant_id))
    }


def list_domains(session: Session, tenant_id: str) -> list[TenantDomain]:
    return list(
        session.scalars(
            select(TenantDomain).where(TenantDomain.tenant_id == tenant_id).order_by(TenantDomain.domain)
        )
    )


def find_domain(session: Session, tenant_id: str, domain: str, *, lock: bool = False) -> TenantDomain:
    try:
        name = normalise_domain(domain)
    except DomainError as exc:
        raise NotFound(f"no domain {domain!r} in this tenant") from exc
    query = select(TenantDomain).where(TenantDomain.tenant_id == tenant_id, TenantDomain.domain == name)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise NotFound(f"no domain {name} in this tenant")
    return row


def verified_elsewhere(session: Session, tenant_id: str, domain: str) -> bool:
    """Whether another tenant holds `domain` as verified. Reviewed system context: the answer is yes or no,
    nothing about the other tenant."""
    with system_context(session, "domain claim: verified by another tenant"):
        return bool(
            session.scalar(
                select(
                    exists().where(
                        TenantDomain.domain == domain,
                        TenantDomain.status == "verified",
                        TenantDomain.tenant_id != tenant_id,
                    )
                )
            )
        )


def verified_anywhere(session: Session, domain: str) -> bool:
    """Whether some tenant on the installation holds `domain` as verified (TEMPA-061: an Entra e-mail at such
    a domain, with `xms_edov`, counts as verified). Reviewed system context: the answer is yes or no, nothing
    about the tenant."""
    with system_context(session, "sign-in: is an Entra e-mail's domain verified by a tenant"):
        return bool(
            session.scalar(
                select(exists().where(TenantDomain.domain == domain, TenantDomain.status == "verified"))
            )
        )


def taken_message(domain: str) -> str:
    return (
        f"{domain} is verified by another Tempa tenant. A domain belongs to one tenant; if it should be "
        "yours, ask that tenant to remove it, or contact the operators."
    )


# --- changing -----------------------------------------------------------------------------------------------


def add_domain(session: Session, principal: Principal, domain: str) -> TenantDomain:
    name = normalise_domain(domain)
    tenant_id = principal.tenant_id
    if session.scalar(
        select(TenantDomain.id).where(TenantDomain.tenant_id == tenant_id, TenantDomain.domain == name)
    ):
        raise DomainConflict(f"{name} is already one of this tenant's domains")
    if verified_elsewhere(session, tenant_id, name):
        raise DomainConflict(taken_message(name))
    row = TenantDomain(
        tenant_id=tenant_id,
        domain=name,
        token=secrets.token_hex(16),
        status="pending",
        join_policy="off",
        created_by=principal.actor,
        created_at=now(),
    )
    session.add(row)
    session.flush()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=principal.actor,
        action=audit.Action.DOMAIN_ADD,
        target=name,
    )
    return row


def apply_check(session: Session, row: TenantDomain, check: Check, actor: str, at: datetime) -> str:
    """Record a check's outcome on the (locked) row: verify, lapse, or note the failure. Returns the status.
    Raises DomainConflict when another tenant verified the domain first."""
    row.checked_at = at
    row.check_error = None if check.found else check.detail
    if check.found:
        row.verified_at = at
        session.flush()
        if row.status != "verified":
            if verified_elsewhere(session, row.tenant_id, row.domain):
                row.check_error = taken_message(row.domain)
                raise DomainConflict(taken_message(row.domain))
            try:
                with session.begin_nested():
                    row.status = "verified"
                    session.flush()
            except IntegrityError as exc:  # verified elsewhere a moment ago (uq_tenant_domains_verified)
                session.refresh(row)
                raise DomainConflict(taken_message(row.domain)) from exc
            audit.record(
                session,
                tenant_id=row.tenant_id,
                actor=actor,
                action=audit.Action.DOMAIN_VERIFY,
                target=row.domain,
            )
        return row.status
    stale = row.verified_at is None or row.verified_at < at - ERROR_GRACE
    if row.status == "verified" and (check.definite or stale):
        row.status = "lapsed"
        session.flush()
        audit.record(
            session,
            tenant_id=row.tenant_id,
            actor=actor,
            action=audit.Action.DOMAIN_LAPSE,
            target=row.domain,
            details={"result": check.result, "detail": check.detail},
        )
    session.flush()
    return row.status


def verify_domain(
    session: Session, principal: Principal, lookup: TxtLookup, domain: str
) -> tuple[TenantDomain, Check]:
    """Verify now: look the record up and record the outcome."""
    row = find_domain(session, principal.tenant_id, domain, lock=True)
    check = check_txt(lookup, row.domain, row.token)
    apply_check(session, row, check, principal.actor, now())
    return row, check


def set_policy(
    session: Session,
    principal: Principal,
    domain: str,
    join_policy: str | None,
    default_node: str | None,
    *,
    clear_node: bool = False,
) -> TenantDomain:
    row = find_domain(session, principal.tenant_id, domain, lock=True)
    before = (row.join_policy, row.default_node_id)
    if default_node is not None:
        node = session.scalar(
            select(Node).where(Node.tenant_id == principal.tenant_id, Node.key == default_node)
        )
        if node is None:
            raise DomainError(f"no node {default_node!r} in this tenant")
        row.default_node_id = node.id
    elif clear_node:
        row.default_node_id = None
    if join_policy is not None:
        row.join_policy = join_policy
    if row.join_policy != "off" and row.default_node_id is None:
        raise DomainError("choose the node people join (default_node) before turning joining on")
    if (row.join_policy, row.default_node_id) != before:
        session.flush()
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=audit.Action.DOMAIN_POLICY_CHANGE,
            target=row.domain,
            details={
                "join_policy": row.join_policy,
                "default_node": node_keys(session, principal.tenant_id).get(row.default_node_id)
                if row.default_node_id
                else None,
            },
        )
    return row


def remove_domain(session: Session, principal: Principal, domain: str) -> str:
    row = find_domain(session, principal.tenant_id, domain, lock=True)
    name = row.domain
    session.delete(row)
    session.flush()
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.DOMAIN_REMOVE,
        target=name,
    )
    return name


# --- the periodic recheck -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Due:
    id: uuid.UUID
    tenant_id: str
    domain: str
    token: str


def claim_due(session: Session, every: timedelta, at: datetime, limit: int = 50) -> list[Due]:
    """Verified domains not checked for `every`, claimed for this replica (their `checked_at` moves to `at`,
    so another replica skips them). Reviewed system context: the recheck works for every tenant."""
    with system_context(session, "domain recheck: verified domains of every tenant"):
        rows = session.scalars(
            select(TenantDomain)
            .where(
                TenantDomain.status == "verified",
                (TenantDomain.checked_at.is_(None)) | (TenantDomain.checked_at < at - every),
            )
            .order_by(TenantDomain.checked_at.nulls_first())
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            row.checked_at = at
        return [Due(r.id, r.tenant_id, r.domain, r.token) for r in rows]


def record_recheck(session: Session, due: Due, check: Check, at: datetime) -> str | None:
    """Apply a recheck's outcome, unless the domain changed since it was claimed. Reviewed system context."""
    with system_context(session, "domain recheck: verified domains of every tenant"):
        row = session.scalar(
            select(TenantDomain).where(TenantDomain.id == due.id).with_for_update(skip_locked=True)
        )
        if row is None or row.token != due.token or row.status != "verified":
            return None
        return apply_check(session, row, check, RECHECKER, at)


def recheck_due(settings: Settings, lookup: TxtLookup, every: timedelta) -> dict[str, int]:
    """One pass of the periodic recheck: check every due verified domain, lapse the ones whose record is gone.
    The DNS lookups run outside any transaction."""
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    outcome = {"checked": 0, "lapsed": 0}
    at = now()
    while True:
        with factory() as session:
            due = claim_due(session, every, at)  # claimed rows are not due again in this pass
            session.commit()
        if not due:
            return outcome
        for item in due:
            check = check_txt(lookup, item.domain, item.token)
            with factory() as session:
                try:
                    status = record_recheck(session, item, check, at)
                    session.commit()
                except Exception:
                    log.exception("domain recheck of %s (tenant %s) failed", item.domain, item.tenant_id)
                    session.rollback()
                    continue
            outcome["checked"] += 1
            if status == "lapsed":
                outcome["lapsed"] += 1
                log.warning("domain %s of tenant %s lapsed: %s", item.domain, item.tenant_id, check.detail)


async def recheck_loop(settings: Settings, first_delay: float = 300.0) -> None:
    """Every hour (or the recheck period, when shorter), recheck the verified domains that are due."""
    every = timedelta(hours=settings.domain_recheck_hours)
    lookup = get_txt_lookup(settings)
    pause = min(3600.0, every.total_seconds())
    await asyncio.sleep(first_delay)
    while True:
        started = time.monotonic()
        try:
            outcome = await asyncio.to_thread(recheck_due, settings, lookup, every)
            if outcome["checked"]:
                log.info("domain recheck: %s", outcome)
        except Exception:
            log.exception("domain recheck failed")
        await asyncio.sleep(max(1.0, pause - (time.monotonic() - started)))


# --- joining by domain ------------------------------------------------------------------------------------


def domain_join_allowed(login: ProviderIdentity | None, domain: str) -> bool:
    """Whether a login may join through `domain` at all, besides its verified e-mail (TEMPA-062).

    A Google account can carry a verified address at a company's domain without the company managing it (a
    personal Google account created with that address, perhaps by someone who has since left). Only an account
    the domain's Google Workspace manages says so, with the `hd` claim: a Google login joins by domain only
    when `hd` equals the domain. Other providers have no such claim; their verified e-mail is the rule."""
    if login is not None and login.provider == "google":
        return login.hosted_domain is not None and login.hosted_domain == domain
    return True


def tenant_for_domain(session: Session, login: ProviderIdentity) -> str | None:
    """The tenant a login with no membership anywhere may join through its e-mail domain (TEMPA-062): the one
    tenant that verified the domain of the login's provider-verified address and lets people join (`join` or
    `approval`, with a default node). None when the address is not verified, the login may not join by domain
    (`domain_join_allowed`), or no tenant offers it. Reviewed system context: a tenant id by an exact domain,
    the only answer."""
    domain = email_domain(login.email) if login.email_verified else None
    if domain is None or not domain_join_allowed(login, domain):
        return None
    with system_context(session, "sign-in: the tenant a verified e-mail domain joins"):
        tenant: str | None = session.scalar(
            select(TenantDomain.tenant_id).where(
                TenantDomain.domain == domain,
                TenantDomain.status == "verified",
                TenantDomain.join_policy != "off",
                TenantDomain.default_node_id.is_not(None),
            )
        )
    return tenant


def join_by_domain(
    session: Session, user: User, email: str, login: ProviderIdentity | None = None
) -> JoinRequest | None:
    """At sign-in: apply the tenant's join policy for the domain of `email` to `user`. The caller vouches that
    the login's provider verified the address (never call it for an unverified one). Works in the user's
    tenant (row-level security); does nothing for someone who already has a role there, or who joined or asked
    before, nor for a login `domain_join_allowed` refuses (a Google account the domain does not manage)."""
    domain = email_domain(email)
    if domain is None or not domain_join_allowed(login, domain):
        return None
    row = session.scalar(
        select(TenantDomain).where(
            TenantDomain.tenant_id == user.tenant_id,
            TenantDomain.domain == domain,
            TenantDomain.status == "verified",
        )
    )
    if row is None or row.join_policy == "off" or row.default_node_id is None:
        return None
    if session.scalar(select(exists().where(Member.user_id == user.id))):
        return None
    if session.scalar(
        select(exists().where(JoinRequest.tenant_id == user.tenant_id, JoinRequest.user_id == user.id))
    ):
        return None
    node = session.get(Node, row.default_node_id)
    assert node is not None
    path = node_paths(session, user.tenant_id)[node.id]
    at = now()
    address = email.strip().lower()
    joins = row.join_policy == "join"
    request = JoinRequest(
        tenant_id=user.tenant_id,
        user_id=user.id,
        domain_id=row.id,
        email=address,
        node_id=node.id,
        status="joined" if joins else "pending",
        decided_at=at if joins else None,
        decided_by=f"domain {domain}" if joins else None,
        created_at=at,
    )
    try:
        with session.begin_nested():
            session.add(request)
            session.flush()
    except IntegrityError:
        return None  # the same person's concurrent sign-in did it (one row per person and tenant)
    details: dict[str, Any] = {"domain": domain, "role": JOIN_ROLE, "join_request": str(request.id)}
    if joins:
        add_manual(session, user, node, JOIN_ROLE)
        audit.record(
            session,
            tenant_id=user.tenant_id,
            actor=address,
            action=audit.Action.MEMBER_DOMAIN_JOIN,
            target=address,
            node=path,
            details=details,
        )
        audit.record(
            session,
            tenant_id=user.tenant_id,
            actor=address,
            action=audit.Action.MEMBER_GRANT,
            target=address,
            node=path,
            details={"role": JOIN_ROLE, "source": "manual", "domain": domain},
        )
        log.info("user %s joined %s through domain %s", user.id, node.key, domain)
    else:
        audit.record(
            session,
            tenant_id=user.tenant_id,
            actor=address,
            action=audit.Action.MEMBER_JOIN_REQUEST,
            target=address,
            node=path,
            details=details,
        )
        notifications.join_requested(session, request, path, domain)
        log.info("user %s asked to join %s through domain %s", user.id, node.key, domain)
    return request


def join_request_json(request: JoinRequest, node_key: str, domain: str | None) -> dict[str, Any]:
    return {
        "id": str(request.id),
        "email": request.email,
        "node": node_key,
        "role": JOIN_ROLE,
        "domain": domain,
        "status": request.status,
        "created_at": request.created_at.isoformat() if request.created_at else None,
        "decided_by": request.decided_by,
        "decided_at": request.decided_at.isoformat() if request.decided_at else None,
    }


def pending_requests(session: Session, principal: Principal) -> list[dict[str, Any]]:
    """The pending join requests the principal may decide (they may assign `developer` on the node), oldest
    first."""
    paths = node_paths(session, principal.tenant_id)
    keys = node_keys(session, principal.tenant_id)
    rows = session.execute(
        select(JoinRequest, TenantDomain.domain)
        .outerjoin(TenantDomain, TenantDomain.id == JoinRequest.domain_id)
        .where(JoinRequest.tenant_id == principal.tenant_id, JoinRequest.status == "pending")
        .order_by(JoinRequest.created_at, JoinRequest.id)
    ).all()
    return [
        join_request_json(request, keys[request.node_id], domain)
        for request, domain in rows
        if principal.may_assign(JOIN_ROLE, paths[request.node_id])
    ]


def decide(
    session: Session, principal: Principal, request_id: uuid.UUID, *, approve: bool
) -> tuple[JoinRequest, str, str | None]:
    """Approve (the person gets `developer` on the request's node) or deny a pending join request."""
    request = session.scalar(
        select(JoinRequest)
        .where(JoinRequest.tenant_id == principal.tenant_id, JoinRequest.id == request_id)
        .with_for_update()
    )
    if request is None:
        raise NotFound("no such join request")
    node = session.get(Node, request.node_id)
    assert node is not None
    path = node_paths(session, principal.tenant_id)[node.id]
    require_assign(principal, JOIN_ROLE, path)
    if request.status != "pending":
        raise Conflict(f"the join request is already {request.status}")
    domain = (
        session.scalar(select(TenantDomain.domain).where(TenantDomain.id == request.domain_id))
        if request.domain_id
        else None
    )
    at = now()
    request.status = "approved" if approve else "denied"
    request.decided_at, request.decided_by = at, principal.actor
    details: dict[str, Any] = {"role": JOIN_ROLE, "join_request": str(request.id), "domain": domain}
    if approve:
        user = session.get(User, request.user_id)
        assert user is not None
        granted = add_manual(session, user, node, JOIN_ROLE)
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=audit.Action.MEMBER_JOIN_APPROVE,
            target=request.email,
            node=path,
            details=details,
        )
        if granted:
            audit.record(
                session,
                tenant_id=principal.tenant_id,
                actor=principal.actor,
                action=audit.Action.MEMBER_GRANT,
                target=request.email,
                node=path,
                details={"role": JOIN_ROLE, "source": "manual", "join_request": str(request.id)},
            )
    else:
        session.flush()
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=audit.Action.MEMBER_JOIN_DENY,
            target=request.email,
            node=path,
            details=details,
        )
    return request, node.key, domain
