"""Which Tempa tenant a request works in (TEMPA-050).

The tenant always comes from the caller: a device token carries it (`tid`, checked against the device's user),
and an Entra sign-in is mapped to a tenant here, from the Entra directory (`tid` claim) it comes from.

`TEMPA_TENANT_ID` is the installation's **home tenant**: the tenant its own Entra directory
(`TEMPA_ENTRA_TENANT_ID`), the env-configured config repo and the demo belong to. Only `home_tenant` reads
it, so it cannot creep back into a request path (a test guards that).

Another tenant claims an Entra directory by listing it in its platform settings (TEMPA-052, assigned by the
installation's operator): `tenants.platform_settings = {"entra_tenant_ids": ["<directory id>", ...]}`. A
directory nobody claims, or that two tenants claim, has no tenant.

With Microsoft sign-in for any organisation (TEMPA-061, `TEMPA_ENTRA_MULTI_TENANT`) a sign-in may come from a
directory nobody claims. It then enters a tenant the way a Google or GitHub login does (an invite, the
account's memberships, a verified domain: `auth.deps`, `services/signin_tenant.py`), never with its
directory's groups, and never as an operator or bootstrap admin. Directories are still assigned only by the
operators. When such a login's e-mail counts as verified: `entra_email_trusted`.
"""

import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.entra import EntraClaims
from tempa_api.config import Mode, Settings
from tempa_api.db.models import Tenant
from tempa_api.db.rls import system_context
from tempa_api.modules import loader

log = logging.getLogger("tempa.tenancy")

ENTRA_DIRECTORIES = "entra_tenant_ids"
"""Key in a tenant's platform settings: the Entra directory ids whose sign-ins belong to that tenant."""

_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def is_tenant_id(value: str) -> bool:
    """Whether `value` can be a tenant id (a slug). Anything a client names as a tenant is checked with it
    before it reaches a query: `X-Tempa-Tenant`, `tempa login --tenant`, the device page's choice."""
    return bool(_TENANT_ID.match(value))


class NoTenant(Exception):
    """The sign-in comes from an Entra directory that no tenant on this installation claims (or that several
    claim: `ambiguous`, a misconfiguration)."""

    def __init__(self, directory: str, *, ambiguous: bool = False) -> None:
        super().__init__(
            f"Your Entra directory {directory} is not connected to a Tempa tenant on this installation."
        )
        self.directory = directory
        self.ambiguous = ambiguous


def home_tenant(settings: Settings) -> str:
    """The tenant of the installation's own Entra directory, its env-configured sources and the demo."""
    return settings.tenant_id


def mode(settings: Settings) -> Mode:
    """Whether this installation serves one tenant or many (TEMPA-322, docs/operations/dedicated.md).

    `TEMPA_MODE` when it is set; the deprecated `TEMPA_DEDICATED_TENANT` means `single`. Unset: `multi` when
    an active module provides the multi-tenant lifecycle (Tempa Cloud's `cloud` module, so the shared
    installation needs no new variable), else `single`.
    """
    if settings.dedicated_tenant is not None:
        return "single"
    if settings.mode is not None:
        return settings.mode
    return "multi" if loader.tenant_lifecycle_module() is not None else "single"


def pinned_tenant(settings: Settings) -> str | None:
    """The one tenant of a single-tenant installation (TEMPA-322; TEMPA-059's dedicated installation), else
    None: the home tenant, or the deprecated `TEMPA_DEDICATED_TENANT` (which is the home tenant too)."""
    if mode(settings) == "multi":
        return None
    return settings.dedicated_tenant or settings.tenant_id


def check_mode(settings: Settings) -> None:
    """Refuses to start (`ModeError`) a multi-tenant installation without a module that provides the
    multi-tenant lifecycle: the core alone has no way to create, suspend or delete a tenant. Logs the
    deprecated alias."""
    if settings.dedicated_tenant is not None:
        log.warning(
            "TEMPA_DEDICATED_TENANT is deprecated: set TEMPA_MODE=single and TEMPA_TENANT_ID=%s instead",
            settings.dedicated_tenant,
        )
    if settings.mode == "multi" and loader.tenant_lifecycle_module() is None:
        raise ModeError(
            "TEMPA_MODE=multi needs a module that provides the multi-tenant lifecycle (Tempa Cloud's cloud "
            "module) and none of the active modules does: leave TEMPA_MODE out or set it to single"
        )


class ModeError(RuntimeError):
    """The installation's tenant mode cannot run with its modules: tempa-api does not start."""


def outside_pin(settings: Settings, tenant_id: str | None) -> str | None:
    """Why a dedicated installation refuses to work in `tenant_id` (not its pinned tenant), else None."""
    pinned = pinned_tenant(settings)
    if pinned is None or tenant_id is None or tenant_id == pinned:
        return None
    return f"This Tempa installation is dedicated to tenant {pinned}; tenant {tenant_id} is not served here."


def is_operator(settings: Settings, *, tenant_id: str, directory: str, email: str) -> bool:
    """Whether a verified Entra sign-in is one of the installation's operators (TEMPA-055).

    Only `TEMPA_OPERATORS` signed in to the home tenant through the installation's own Entra directory: the
    directory the home tenant's people come from, which Devleaps runs, so the e-mail is one Devleaps gave out.
    Another directory, even one the home tenant also claims, could hand out any address; device tokens and
    other tenants never get here (`auth.deps`).
    """
    home_directory = (settings.entra_tenant_id or "").strip().lower()
    if tenant_id != home_tenant(settings) or not home_directory:
        return False
    if directory.strip().lower() != home_directory:
        return False
    operators = {o.strip().lower() for o in settings.operators if o.strip()}
    return email.strip().lower() in operators


def bootstrap_applies(settings: Settings, *, tenant_id: str, directory: str) -> bool:
    """Whether a verified Entra sign-in into `tenant_id`, the tenant its directory maps to, may be one of the
    tenant's bootstrap admins (`bootstrap_admins`, and for the home tenant the `TEMPA_BOOTSTRAP_ADMINS`
    fallback). The operators' rule (`is_operator`): the e-mail must come from a directory that tenant's people
    are issued by. For the home tenant that is only the installation's own directory (a second directory it
    also claims could hand out any address); another tenant's directories are the ones the operator assigned
    it. Callers ask only for an Entra sign-in to its own tenant: Google and GitHub logins, device tokens and
    switched tenants never get a bootstrap binding (`auth.deps`)."""
    if tenant_id != home_tenant(settings):
        return True
    home_directory = (settings.entra_tenant_id or "").strip().lower()
    return bool(home_directory) and directory.strip().lower() == home_directory


def directories_of(tenant_settings: Mapping[str, Any]) -> frozenset[str]:
    """The Entra directory ids a tenant's settings claim, lower-cased; anything malformed claims nothing."""
    value = tenant_settings.get(ENTRA_DIRECTORIES)
    if not isinstance(value, list):
        return frozenset()
    return frozenset(d.strip().lower() for d in value if isinstance(d, str) and d.strip())


def tenant_for_directory(
    directory: str, *, claimed_by: Iterable[str], home_tenant: str, home_directory: str | None
) -> str | None:
    """The one tenant an Entra directory belongs to, or None when none or several do.

    `claimed_by` are the tenants whose settings list the directory; the installation's own directory also
    belongs to the home tenant. Two different tenants for one directory is a misconfiguration: never guess.
    """
    candidates = set(claimed_by)
    if home_directory and directory.strip().lower() == home_directory.strip().lower():
        candidates.add(home_tenant)
    return candidates.pop() if len(candidates) == 1 else None


def tenant_for_entra(session: Session, settings: Settings, directory: str) -> str:
    """The tenant of a verified Entra sign-in from `directory`; raises NoTenant when there is none.

    Reads every tenant's directory claims, before the tenant is known: the system context (TEMPA-051).
    """
    wanted = directory.strip().lower()
    with system_context(session, "entra sign-in to tenant mapping"):
        rows = session.execute(
            select(Tenant.id, Tenant.platform_settings).where(
                Tenant.platform_settings.has_key(ENTRA_DIRECTORIES)
            )
        ).all()
    claimed_by = [
        tenant_id for tenant_id, tenant_settings in rows if wanted in directories_of(tenant_settings)
    ]
    tenant = tenant_for_directory(
        wanted,
        claimed_by=claimed_by,
        home_tenant=home_tenant(settings),
        home_directory=settings.entra_tenant_id,
    )
    if tenant is None:
        raise NoTenant(directory, ambiguous=bool(claimed_by))
    return tenant


def entra_email_trusted(
    claims: EntraClaims, *, directory_tenant: str | None, domain_verified_in_tempa: bool
) -> bool:
    """The rule for when an Entra sign-in's e-mail counts as verified (TEMPA-061), so it may link accounts,
    accept invites and join by domain like a Google or GitHub address (`signin_tenant.entra_email_verified`
    looks the domain up). Both must hold, else it is not verified (fail closed):

    1. the token vouches for the address: `xms_edov` is true (the address's domain is verified by the
       directory's admins in Entra, or a guest's address was proven to Microsoft) and the token's `email`
       claim is the address Tempa uses (`EntraClaims.email_domain_verified`). Without the optional claim on
       the app registration, never;
    2. Tempa trusts where it comes from: the operators assigned the directory to a tenant
       (`directory_tenant`), or a tenant proved the address's domain to Tempa (a verified domain, TEMPA-065).
    """
    if not claims.email_domain_verified:
        return False
    return directory_tenant is not None or domain_verified_in_tempa
