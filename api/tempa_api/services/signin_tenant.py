"""Which tenant a sign-in enters when its login does not decide it (TEMPA-062, TEMPA-063, TEMPA-113).

An Entra sign-in brings its tenant along (its directory, `tenancy.tenant_for_entra`), unless it asks for
another tenant (`tempa login --tenant`, tempa-web's `/login?tenant=`) or its directory belongs to no tenant.
A Google, GitHub or e-mail login has no directory; the installation's OIDC provider is the home tenant's
directory when it sends groups (TEMPA-336, `oidc_directory`), for a person whose groups give a role there. In
those cases the tenant comes from, in this order:

1. **a requested tenant**: the tenant of the invite whose link the person followed, or the tenant asked for
   with `?tenant=` or `tempa login --tenant` (entered only when the person belongs to it, holds a pending
   invite there for their provider-verified e-mail, or may join it through its verified domain);
2. **the account's memberships** (and the OIDC directory's tenant): one tenant, that one; several, the
   person chooses;
3. **pending invites for the login's verified address** (TEMPA-063): one tenant, that one; several, the
   person chooses; the sign-in then accepts the invites;
4. **a verified domain with joining on** (TEMPA-065): the tenant that verified the domain of the login's
   provider-verified address (for Google, also its `hd`), which the sign-in then joins.

Nothing else: no tenant is ever created, and a login that matches none of these is told to ask for an invite.
Whether the tenant is active is checked by the caller right before it signs in there (TEMPA-055).
"""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from tempa_api.auth.entra import EntraClaims
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.config import Settings
from tempa_api.db.models import Tenant
from tempa_api.db.rls import system_context
from tempa_api.services.accounts import LinkRequired, TenantMembership, account_of, tenants_of
from tempa_api.services.config import live_model
from tempa_api.services.domains import email_domain, tenant_for_domain, verified_anywhere
from tempa_api.services.memberships import invited_tenants
from tempa_api.services.users import group_bindings
from tempa_api.tenancy import entra_email_trusted, home_tenant

NO_ORGANISATION = (
    "You are not part of a Tempa organisation yet. Ask your organisation's Tempa admin for an invite, then "
    "open the invite link."
)


@dataclass(frozen=True)
class Enter:
    tenant_id: str


@dataclass(frozen=True)
class Choose:
    tenants: tuple[TenantMembership, ...]


@dataclass(frozen=True)
class Refused:
    reason: str
    """`no_organisation`, `not_a_member` or `link_required` (TEMPA-212): tempa-web shows a message for it."""
    message: str


Choice = Enter | Choose | Refused


def choose_tenant(
    session: Session,
    login: ProviderIdentity,
    *,
    requested: str | None = None,
    invited: str | None = None,
    directory: TenantMembership | None = None,
) -> Choice:
    """Where `login` signs in to; see the module docstring for the order. Creates nothing. `directory`: the
    tenant whose directory the login comes from (`oidc_directory`), which counts as a membership."""
    try:
        account = account_of(session, login)
    except LinkRequired as exc:
        # A new login with the verified address of an existing account (TEMPA-212): nothing is created.
        return Refused("link_required", str(exc))
    if invited is not None:
        return Enter(invited)
    memberships = tuple(tenants_of(session, account)) if account is not None else ()
    if directory is not None and all(t.tenant_id != directory.tenant_id for t in memberships):
        memberships = (*memberships, directory)
    if requested is not None:
        if any(t.tenant_id == requested for t in memberships):
            return Enter(requested)
        if tenant_for_domain(session, login) == requested:
            return Enter(requested)
        if login.email_verified and any(t == requested for t, _, _ in invited_tenants(session, login.email)):
            return Enter(requested)  # `sign_in` accepts the invite there (TEMPA-063 rules, TEMPA-113)
        return Refused(
            "not_a_member",
            f"You are not a member of tenant {requested}. Ask one of its admins for an invite.",
        )
    if len(memberships) == 1:
        return Enter(memberships[0].tenant_id)
    if memberships:
        return Choose(memberships)
    invites = invited_tenants(session, login.email) if login.email_verified else []
    if len(invites) == 1:
        return Enter(invites[0][0])
    if invites:
        return Choose(tuple(TenantMembership(t, name, (), status) for t, name, status in invites))
    joinable = tenant_for_domain(session, login)
    if joinable is not None:
        return Enter(joinable)
    return Refused("no_organisation", NO_ORGANISATION)


def oidc_directory(session: Session, settings: Settings, login: ProviderIdentity) -> TenantMembership | None:
    """The home tenant as the directory of an OIDC sign-in (TEMPA-336), or None.

    With `TEMPA_OIDC_GROUPS_CLAIM` set the installation's OIDC provider is the home tenant's directory, as an
    Entra directory is its tenant's: a person whose groups get a role from the home tenant's live config
    enters it like a member (and the sign-in then syncs those roles). Someone whose groups give nothing there
    is not let in by the directory: they need an invite, as with any other login. Reviewed system context:
    before the tenant is chosen, the home tenant's live config and its name and status, nothing else."""
    home = home_tenant(settings)
    if login.provider != "oidc" or not login.groups or not settings.oidc_group_roles(home):
        return None
    with system_context(session, "oidc sign-in: the home tenant's group bindings"):
        live = live_model(session, home)
        tenant = session.get(Tenant, home)
    if live is None or tenant is None or not group_bindings(live[1], login.groups)[0]:
        return None
    return TenantMembership(home, tenant.name, (), tenant.status or "active")


def entra_email_verified(session: Session, claims: EntraClaims, *, directory_tenant: str | None) -> bool:
    """Whether a verified Entra sign-in's e-mail counts as verified (TEMPA-061; the rule is
    `tenancy.entra_email_trusted`). `directory_tenant` is the tenant the token's directory maps to
    (`tenancy.tenant_for_entra`), None for a directory no tenant claims; only then is the domain looked up.

    The answer is stored on the identity when it is first created (`services.accounts`), so it holds for the
    person's sign-ins to every tenant, not only the one being signed into."""
    if not claims.email_domain_verified or directory_tenant is not None:
        return entra_email_trusted(claims, directory_tenant=directory_tenant, domain_verified_in_tempa=False)
    domain = email_domain(claims.email)
    return entra_email_trusted(
        claims,
        directory_tenant=None,
        domain_verified_in_tempa=domain is not None and verified_anywhere(session, domain),
    )
