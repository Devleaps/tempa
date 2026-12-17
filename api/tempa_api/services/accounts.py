"""Accounts, identities and sign-in, independent of any login provider (TEMPA-060).

A person is an **account** (global) with one or more **identities**: a provider and the provider's stable
subject for that person (`entra` + `<directory>/<oid>`, later `google` + `<sub>`, `github` + `<id>`,
`email` + `<address>`). A **user** stays the person's membership in one tenant (roles in `members`, row-level
security as for every tenant table) and points at its account.

`sign_in` resolves identity → account → the user in the tenant being signed into, creating what is missing.
Providers verify their own tokens and hand over a `ProviderIdentity`; nothing here knows a provider, so a new
login (TEMPA-061/062/063) only adds a provider.

Account linking (TEMPA-212): a sign-in never links. A *new* identity whose provider-verified e-mail equals the
verified e-mail of an existing account is refused (`LinkRequired`): the person signs in with the login they
used before and adds this one from that session (`add_login`, *Add a login*, audited `account.login_added`).
Before TEMPA-212 such an identity joined the account on its own (`account.link`): a former employee with the
work address verified on a personal GitHub or Google account would have signed in to their old account and
kept its roles. Identities linked that way stay linked. A login with an unverified e-mail gets its own
account, and an existing identity whose e-mail changes stays on its account (the new address is stored
unverified).

`accounts` and `identities` are global tables: only the system context reaches identities, and a tenant reads
the accounts of its own users only (migration 0007). Sign-in is the one place that works on them, inside one
reviewed `system_context` block; the tenant's users are read and written in the tenant context.

Invites (TEMPA-064): when the identity's e-mail is verified (the same rule as linking), sign-in accepts the
tenant's pending invites for that address (`services.memberships.accept_for_verified_email`). An unverified
e-mail never accepts an invite; the person then uses the invite's link.

Verified domains (TEMPA-065): with the same verified e-mail, sign-in then applies the tenant's join policy for
the address's domain (`services.domains.join_by_domain`): join as developer, or a join request.

Several tenants (TEMPA-066): `tenants_of` lists the tenants an account has a user in, and `member_in` finds
the same person's user in another tenant, the check behind every tenant switch. Both look across tenants for
one account only, in their own reviewed system context.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.auth.identity import ProviderIdentity
from tempa_api.db.models import Account, Identity, JoinRequest, Member, Tenant, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.services.domains import join_by_domain
from tempa_api.services.memberships import Accepted, accept_for_verified_email

__all__ = [
    "ProviderIdentity",
    "SignIn",
    "SignInConflict",
    "TenantMembership",
    "account_of",
    "member_in",
    "sign_in",
    "tenants_of",
]


class SignInConflict(Exception):
    """The tenant already has a membership for this login that belongs to another account."""


LINK_REQUIRED = (
    "This e-mail address belongs to an existing Tempa account. Sign in with the login you used before, then "
    "add this one under Your logins (Add a login)."
)


class LinkRequired(SignInConflict):
    """A new login whose verified e-mail belongs to an existing account (TEMPA-212): never linked."""

    def __init__(self) -> None:
        super().__init__(LINK_REQUIRED)


@dataclass(frozen=True)
class SignIn:
    user: User
    account: Account
    accepted: tuple[Accepted, ...] = ()
    """Invites accepted by this sign-in through its verified e-mail (TEMPA-064)."""
    joined: JoinRequest | None = None
    """What the tenant's verified domain did for this sign-in (TEMPA-065): joined, or a pending request."""


def now() -> datetime:
    return datetime.now(UTC)


def sign_in(session: Session, login: ProviderIdentity, tenant_id: str, *, admitted: bool = True) -> SignIn:
    """Resolve `login` to its account and its user in `tenant_id`, creating either when missing.

    The caller decided that the login may enter `tenant_id` (for Entra: `tenancy.tenant_for_entra`). The
    session works in that tenant afterwards (`bind_tenant`). Does not commit.

    `admitted=False` (TEMPA-216): the login only reached the tenant through an invite link or its verified
    domain, not because it belongs there (its directory, a membership). A user this creates is then pending
    (`User.pending_since`) unless the sign-in accepted an invite or joined through the domain at once; a
    domain join that waits for approval, or an invite for another address, gives no access until a role does.
    """
    email = login.email.strip().lower()
    bind_tenant(session, tenant_id)
    legacy = session.scalar(
        select(User).where(User.tenant_id == tenant_id, User.subject == login.legacy_subject)
    )
    with system_context(session, "sign-in: identities and accounts"):
        account = _account_for(session, login, email, legacy)
        # Whether the identity's e-mail counts as verified now: the same rule as linking (a changed address
        # stays unverified), so an invite is never accepted on an address the person may not control.
        verified = bool(
            session.scalar(
                select(Identity.email_verified).where(
                    Identity.provider == login.provider, Identity.subject == login.subject
                )
            )
        )
    if legacy is not None and legacy.account_id not in (None, account.id):
        raise SignInConflict(f"tenant {tenant_id} has a user for this login on another account")
    user = session.scalar(select(User).where(User.tenant_id == tenant_id, User.account_id == account.id))
    if user is None and legacy is not None:
        user = legacy  # created before accounts (or by the previous release): adopt it
    created = user is None
    if user is None:
        user = User(tenant_id=tenant_id, subject=login.legacy_subject, email=email)
        session.add(user)
    user.account_id = account.id
    user.email = email
    user.name = login.name
    session.flush()
    accepted = accept_for_verified_email(session, user, email) if verified and email else []
    # Verified domains (TEMPA-065): the same verified-e-mail rule; after invites, so an invited person keeps
    # the invite's role and does not also join through the domain.
    # A Google login also needs its `hd` to be the domain (TEMPA-062, `domain_join_allowed`).
    joined = join_by_domain(session, user, email, login) if verified and email else None
    if created and not admitted and not accepted and (joined is None or joined.status != "joined"):
        user.pending_since = now()
        session.flush()
    return SignIn(user=user, account=account, accepted=tuple(accepted), joined=joined)


def _account_for(session: Session, login: ProviderIdentity, email: str, legacy: User | None) -> Account:
    """The account of the login's identity, creating the identity (and perhaps the account) when it is new;
    `LinkRequired` for a new identity whose verified e-mail belongs to an existing account (TEMPA-212).
    System context: identities are global."""
    identity = session.scalar(
        select(Identity).where(Identity.provider == login.provider, Identity.subject == login.subject)
    )
    if identity is not None:
        if identity.email != email:
            # The address changed at the provider: keep it for contact, but it never links (fail closed).
            identity.email = email
            identity.email_verified = False
        identity.last_login_at = now()
        owner = session.get(Account, identity.account_id)
        assert owner is not None
        return owner

    account: Account | None = None
    if legacy is not None and legacy.account_id is not None:
        # The membership exists from before accounts: its account gets this identity, unless it already has
        # another identity of the same provider (a different person, or a reassigned subject).
        candidate = session.get(Account, legacy.account_id)
        taken = session.scalar(
            select(Identity.id).where(
                Identity.account_id == legacy.account_id, Identity.provider == login.provider
            )
        )
        if candidate is not None and taken is None:
            account = candidate
    elif legacy is None and login.email_verified and email and _address_taken(session, email):
        raise LinkRequired()  # never linked at sign-in (TEMPA-212): `add_login` from a signed-in session
    if account is None:
        account = Account(email=email, name=login.name)
        session.add(account)
        session.flush()
    session.add(
        Identity(
            account_id=account.id,
            provider=login.provider,
            subject=login.subject,
            email=email,
            email_verified=login.email_verified,
            last_login_at=now(),
        )
    )
    session.flush()
    return account


@dataclass(frozen=True)
class TenantMembership:
    """One tenant the signed-in account has a user in (TEMPA-066): what `GET /v1/me/tenants` lists."""

    tenant_id: str
    name: str
    roles: tuple[str, ...]
    """The distinct roles the person holds anywhere in that tenant, sorted: a summary, not the bindings."""
    status: str = "active"
    """`active`, `suspended` or `deleting` (TEMPA-055): only an active tenant can be switched into."""


def member_in(
    session: Session,
    tenant_id: str,
    *,
    login: ProviderIdentity | None = None,
    user_id: uuid.UUID | None = None,
) -> User | None:
    """The same person's user in `tenant_id` (TEMPA-066), or None: the account behind a verified `login`, or
    behind the user `user_id` of another tenant, must have a membership there.

    This is the check behind every tenant switch (the `X-Tempa-Tenant` header, `tempa login --tenant`): the
    caller is authenticated, but not yet in the tenant they ask for, so the lookup runs in the system context,
    limited to that one account. Does not bind the session; the caller binds `tenant_id` when a user is found.
    """
    if (login is None) == (user_id is None):
        raise ValueError("give either a login or a user id")
    with system_context(session, "tenant switch: the account's own user in the chosen tenant"):
        if login is not None:
            account_id = session.scalar(
                select(Identity.account_id).where(
                    Identity.provider == login.provider, Identity.subject == login.subject
                )
            )
        else:
            account_id = session.scalar(select(User.account_id).where(User.id == user_id))
        if account_id is None:
            return None  # an unknown login, or a user from before accounts: it is in its own tenant only
        return session.scalar(select(User).where(User.tenant_id == tenant_id, User.account_id == account_id))


def account_of(session: Session, login: ProviderIdentity) -> uuid.UUID | None:
    """The account a login belongs to before any tenant is chosen (TEMPA-062): Google and GitHub logins have
    no directory, so their tenant follows from the account's memberships. None for a new login;
    `LinkRequired` when its verified e-mail belongs to an existing account (TEMPA-212: never linked at
    sign-in). Creates nothing; `sign_in` applies the same rules when it runs. Reviewed system context:
    identities are global, and only this login's identity (or the identities with its verified address) are
    read."""
    email = login.email.strip().lower()
    with system_context(session, "sign-in: the login's account before the tenant is chosen"):
        identity = session.scalar(
            select(Identity).where(Identity.provider == login.provider, Identity.subject == login.subject)
        )
        if identity is not None:
            return identity.account_id
        if login.email_verified and email and _address_taken(session, email):
            raise LinkRequired()
    return None


def tenants_of(session: Session, account_id: uuid.UUID) -> list[TenantMembership]:
    """Every tenant the account has a user in, with a summary of the person's roles there (TEMPA-066).

    Users and members are tenant tables, and the answer spans tenants: the system context, limited to this one
    account's own users. Nothing about other people is read.
    """
    with system_context(session, "the signed-in account's own tenants"):
        rows = session.execute(
            select(User.id, User.tenant_id, Tenant.name, Tenant.status)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(User.account_id == account_id)
        ).all()
        roles: dict[uuid.UUID, set[str]] = {}
        if rows:
            for user_id, role in session.execute(
                select(Member.user_id, Member.role).where(Member.user_id.in_([r.id for r in rows]))
            ):
                roles.setdefault(user_id, set()).add(role)
    return sorted(
        (
            TenantMembership(
                tenant_id=r.tenant_id,
                name=r.name,
                roles=tuple(sorted(roles.get(r.id, ()))),
                status=r.status or "active",
            )
            for r in rows
        ),
        key=lambda t: t.tenant_id,
    )


def _address_taken(session: Session, email: str) -> bool:
    """Whether some account already has a login with this verified e-mail (TEMPA-212). System context."""
    return bool(
        session.scalar(
            select(func.count())
            .select_from(Identity)
            .where(Identity.email_verified.is_(True), func.lower(Identity.email) == email)
        )
    )


# --- the person's own logins (TEMPA-212) -----------------------------------------------------------------


class LoginError(Exception):
    """Adding or removing a login is refused; `status` is the HTTP status that says why."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


DIRECTORY_MANAGED = (
    "Your organisation manages your Tempa account through its directory (Microsoft Entra ID or its own "
    "single sign-on): only a login of that directory can be added to it."
)
DIRECTORY_PROVIDERS = ("entra", "oidc")
"""The logins whose sign-ins replace group roles (`source = config`); only these can be added to an account
that holds such roles (TEMPA-212, TEMPA-336)."""


def logins_of(session: Session, account_id: uuid.UUID) -> list[Identity]:
    """The account's logins, oldest first. Reviewed system context: identities are global; one account's."""
    with system_context(session, "account: the person's own logins"):
        return list(
            session.scalars(
                select(Identity).where(Identity.account_id == account_id).order_by(Identity.created_at)
            )
        )


def has_verified_address(session: Session, account_id: uuid.UUID | None, email: str) -> bool:
    """Whether the account has a login whose provider verified `email` (TEMPA-222: an invite's address).
    Reviewed system context: one account's identities, yes or no."""
    if account_id is None:
        return False
    with system_context(session, "account: the person's own logins"):
        return bool(
            session.scalar(
                select(func.count())
                .select_from(Identity)
                .where(
                    Identity.account_id == account_id,
                    Identity.email_verified.is_(True),
                    func.lower(Identity.email) == email.strip().lower(),
                )
            )
        )


def directory_managed(session: Session, account_id: uuid.UUID) -> bool:
    """Whether the account holds roles from Entra groups in some tenant (`source = config`): its access is
    managed in an Entra directory, so only an Entra login may be added. Reviewed system context: this one
    account's users across tenants, yes or no."""
    with system_context(session, "account: the person's own logins"):
        return bool(
            session.scalar(
                select(func.count())
                .select_from(Member)
                .join(User, User.id == Member.user_id)
                .where(User.account_id == account_id, Member.source == "config")
            )
        )


def add_login(session: Session, account_id: uuid.UUID, login: ProviderIdentity) -> Identity:
    """Add `login` to the signed-in person's account (TEMPA-212, *Add a login*). Refused (`LoginError`) when
    the login is already an account's, or when the account is managed through a directory (it holds group
    roles) and the login is not a directory's (Entra, or the OIDC provider, TEMPA-336). Does not commit."""
    if login.provider not in DIRECTORY_PROVIDERS and directory_managed(session, account_id):
        raise LoginError(DIRECTORY_MANAGED, 403)
    with system_context(session, "account: the person's own logins"):
        owner = session.scalar(
            select(Identity.account_id).where(
                Identity.provider == login.provider, Identity.subject == login.subject
            )
        )
        if owner == account_id:
            raise LoginError("This login is already one of your logins.", 409)
        if owner is not None:
            raise LoginError("This login belongs to another Tempa account. Sign in with it to use it.", 409)
        identity = Identity(
            account_id=account_id,
            provider=login.provider,
            subject=login.subject,
            email=login.email.strip().lower(),
            email_verified=login.email_verified,
        )
        session.add(identity)
        session.flush()
    return identity


def remove_login(session: Session, account_id: uuid.UUID, identity_id: uuid.UUID) -> Identity:
    """Remove one of the account's logins; never the last one (409). Does not commit."""
    with system_context(session, "account: the person's own logins"):
        identity = session.get(Identity, identity_id)
        if identity is None or identity.account_id != account_id:
            raise LoginError("no such login", 404)
        count = session.scalar(
            select(func.count()).select_from(Identity).where(Identity.account_id == account_id)
        )
        if (count or 0) <= 1:
            raise LoginError("This is your only login: add another one before you remove it.", 409)
        session.delete(identity)
        session.flush()
    return identity
