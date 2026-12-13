"""The first-run checklist of the caller's tenant (TEMPA-106, TEMPA-255, docs/onboarding.md): read or hide it.

For the tenant's platform owner (`tenant.settings` on the tenant node), in their own tenant only: the session
is bound to the caller's tenant and there is no tenant in the path. The progress is derived on every read
(`services/onboarding.py`); only the dismissal is stored, and audited (`tenant.onboarding_change`).
"""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Tenant
from tempa_api.modules.loader import installed
from tempa_api.services import onboarding
from tempa_api.services.users import ensure_tenant

router = APIRouter(prefix="/v1/tenant", tags=["admin"])

Owner = Annotated[Principal, Depends(require_any(Permission.TENANT_SETTINGS))]


class OnboardingPatch(BaseModel):
    """`PATCH /v1/tenant/onboarding`: put the checklist away (`true`) or bring it back (`false`)."""

    model_config = ConfigDict(extra="forbid")

    dismissed: bool


def _owner(principal: Principal) -> None:
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))


def _answer(session: Session, settings: Settings, tenant: Tenant) -> dict[str, Any]:
    found = onboarding.facts(session, settings, tenant)
    # Choosing a plan is a step only where plans exist (TEMPA-320: the cloud module's `plans` feature).
    plans = "plans" in installed().features()
    return onboarding.checklist(found, tenant_id=tenant.id, public_url=settings.public_url, plans=plans)


@router.get("/onboarding")
def get_onboarding(principal: Owner, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """The first-run steps in order (install and log in, the first decision, make the baseline your own, add
    your teams, invite your developers, and choose a plan where the installation has plans), each with `done`
    derived from devices, decide calls, config versions, the tree, people and the plan, what to do next (the
    install commands per harness) with the tempa-web page where it is done, and whether a platform owner
    dismissed the checklist."""
    _owner(principal)
    return _answer(session, settings, ensure_tenant(session, principal.tenant_id))


@router.patch("/onboarding")
def update_onboarding(
    body: OnboardingPatch, principal: Owner, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Dismiss the checklist for the whole tenant, or bring it back. Idempotent: a repeat changes nothing and
    records nothing. Audited `tenant.onboarding_change`."""
    _owner(principal)
    tenant = ensure_tenant(session, principal.tenant_id)
    if body.dismissed != (tenant.onboarding_dismissed_at is not None):
        tenant.onboarding_dismissed_at = datetime.now(UTC) if body.dismissed else None
        tenant.onboarding_dismissed_by = principal.actor if body.dismissed else None
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=audit.Action.TENANT_ONBOARDING_CHANGE,
            target=principal.tenant_id,
            details={"dismissed": body.dismissed},
        )
        session.commit()
    return _answer(session, settings, tenant)
