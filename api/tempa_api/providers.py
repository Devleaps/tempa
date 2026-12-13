"""The core's interfaces that a module may provide, with the Community defaults (TEMPA-321, docs/modules.md).

Community is the whole product without plans or limits, on one tenant, without billing. The core asks these
interfaces instead of the plan catalogue, the operators' tenant lifecycle or Stripe:

- `Entitlements`: the plan's word on a tenant (a retention cap, the decision trail, a limit, a notice).
  Community: everything allowed, no limits, no plan.
- `TenantLifecycle`: whether tenants are created, suspended and deleted here, and whether signup is open.
  Community: one tenant; all of that is refused, signup is closed.
- `BillingHooks`: the background work billing needs. Community: nothing.
- `TenantExtras` (interface 1.6): what the operators' console and the first-run checklist show of plans,
  billing and partners, and what follows a partner role's revoke. Community: nothing.

A module provides one with `Module.entitlements`, `Module.tenants`, `Module.billing` or `Module.extras`; at
most one active module may provide each. `create_app` installs what applies (`install`); the core reads it
with `active()`.
"""

from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from sqlalchemy.orm import Session

from tempa_api.config import Settings

if TYPE_CHECKING:
    from starlette.responses import Response

    from tempa_api.auth.identity import ProviderIdentity
    from tempa_api.db.models import Tenant

DECISION_TRAIL = "decision_trail"
"""The profile setting, and the entitlement, for the decision trail (#678)."""


@dataclass(frozen=True)
class RetentionCap:
    """The most days a tenant keeps telemetry under its plan (None: no cap) and the plan's name (None: no
    plans)."""

    plan: str | None = None
    days: int | None = None


@dataclass(frozen=True)
class FeatureAccess:
    """Whether a tenant's plan includes a feature; when not, the plans that do and the refusal to show."""

    allowed: bool = True
    needs_plan: str | None = None
    refusal: str | None = None


class Entitlements(Protocol):
    """The plan's word on a tenant. Each method reads in a session that sees the tenant's rows."""

    def retention_cap(self, session: Session, settings: Settings, tenant: str) -> RetentionCap: ...

    def decision_trail(self, session: Session, settings: Settings, tenant: str) -> FeatureAccess: ...

    def limit_refusal(self, session: Session, settings: Settings, tenant: str, key: str) -> str | None:
        """Why an admin action is refused because the tenant is over entitlement `key` (409); None: go on."""
        ...

    def session_notice(self, session: Session, settings: Settings, tenant: str) -> str | None:
        """The one neutral line for a developer's session summary; None: nothing. Never raises."""
        ...

    def plan(self, session: Session, settings: Settings, tenant: str) -> dict[str, Any] | None:
        """The tenant's plan with its entitlements and usage, as its platform owners read it (None: no
        plans)."""
        ...


TenantAction = Literal["create", "suspend", "delete"]
"""`create` also covers what only several tenants have: partner tenants, directory requests, signup
allowances. `suspend` covers reactivating."""


class TenantLifecycle(Protocol):
    def refusal(self, settings: Settings, action: TenantAction) -> str | None:
        """Why the action is not on this installation (404); None: allowed (the operator checks still
        apply)."""
        ...

    def signup_open(self, settings: Settings) -> bool: ...

    def offer_signup(
        self, session: Session, settings: Settings, pending: dict[str, Any], identity: "ProviderIdentity"
    ) -> "Response | None":
        """After a sign-in that came to sign up (interface 1.6): the signup form, a refusal (a response), or
        None to sign in as usual. Asked only while `signup_open`."""
        ...


class BillingHooks(Protocol):
    def loops(self, settings: Settings) -> list[tuple[str, Coroutine[Any, Any, None]]]:
        """The background loops to start in the lifespan, by name: started at once, cancelled at its
        end."""
        ...


class CommunityEntitlements:
    """Community has no plans: everything allowed, no limits."""

    def retention_cap(self, session: Session, settings: Settings, tenant: str) -> RetentionCap:
        return RetentionCap()

    def decision_trail(self, session: Session, settings: Settings, tenant: str) -> FeatureAccess:
        return FeatureAccess()

    def limit_refusal(self, session: Session, settings: Settings, tenant: str, key: str) -> str | None:
        return None

    def session_notice(self, session: Session, settings: Settings, tenant: str) -> str | None:
        return None

    def plan(self, session: Session, settings: Settings, tenant: str) -> dict[str, Any] | None:
        return None


ONE_TENANT = (
    "Not on this installation: it serves one tenant, without tenant creation, suspension or deletion, signup "
    "or partner tenants."
)


class OneTenant:
    """Community runs one tenant: nothing creates, suspends or deletes one, and signup is closed."""

    def refusal(self, settings: Settings, action: TenantAction) -> str | None:
        return ONE_TENANT

    def signup_open(self, settings: Settings) -> bool:
        return False

    def offer_signup(
        self, session: Session, settings: Settings, pending: dict[str, Any], identity: "ProviderIdentity"
    ) -> "Response | None":
        return None


class NoBilling:
    def loops(self, settings: Settings) -> list[tuple[str, Coroutine[Any, Any, None]]]:
        return []


class TenantExtras(Protocol):
    """What a module adds to the core's views of tenants (interface 1.6): the cloud module's plans, billing
    and partner relationships in the operators' console and the first-run checklist."""

    def operator_list(self, settings: Settings) -> dict[str, Any]:
        """Keys for the operators' tenant list (the create dialog's plans, whether billing is on)."""
        ...

    def operator_tenant(self, settings: Settings, tenant: "Tenant") -> dict[str, Any]:
        """Keys for one tenant in the operators' list and detail (its plan)."""
        ...

    def operator_detail(self, session: Session, settings: Settings, tenant_id: str) -> dict[str, Any]:
        """Keys for one tenant's detail (its directory requests). The operator's session."""
        ...

    def plan_ref(self, settings: Settings, stored: str | None) -> dict[str, Any] | None:
        """`{id, name, assigned}` of the plan that applies to a tenant with `stored` (`assigned`: one was
        chosen, not the default); None without plans."""
        ...

    def after_partner_role_revoke(
        self, settings: Settings, client_id: str, actor: str, email: str, node: str, role: str
    ) -> None:
        """A client's admin revoked a role a partner's person held there (TEMPA-168)."""
        ...


class NoExtras:
    """Community: no plans, no billing, no partners: nothing to add."""

    def operator_list(self, settings: Settings) -> dict[str, Any]:
        return {}

    def operator_tenant(self, settings: Settings, tenant: "Tenant") -> dict[str, Any]:
        return {}

    def operator_detail(self, session: Session, settings: Settings, tenant_id: str) -> dict[str, Any]:
        return {}

    def plan_ref(self, settings: Settings, stored: str | None) -> dict[str, Any] | None:
        return None

    def after_partner_role_revoke(
        self, settings: Settings, client_id: str, actor: str, email: str, node: str, role: str
    ) -> None:
        return None


@dataclass(frozen=True)
class Providers:
    entitlements: Entitlements
    tenants: TenantLifecycle
    billing: BillingHooks
    extras: TenantExtras = field(default_factory=NoExtras)


COMMUNITY = Providers(
    entitlements=CommunityEntitlements(), tenants=OneTenant(), billing=NoBilling(), extras=NoExtras()
)

_installed: list[Providers] = []


def install(providers: Providers) -> None:
    """What applies from now on: `create_app` installs what its modules provide."""
    _installed[:] = [providers]


def active() -> Providers:
    """The providers `create_app` installed. Before any app was created this is an error, not a default: a
    silent Community would drop the installation's plans and billing without a word."""
    if not _installed:
        raise RuntimeError("no providers installed: create the app (tempa_api.main.create_app) first")
    return _installed[0]


def signup_open(settings: Settings) -> bool:
    """Whether self-serve signup (TEMPA-105) is open on this installation: never in Community."""
    return active().tenants.signup_open(settings)
