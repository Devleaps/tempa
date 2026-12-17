"""The Privacy page (TEMPA-292): what a tenant's telemetry keeps, for its platform owners and auditors
(TEMPA-288). The evidence report and the DPIA starter are the evidence module's (TEMPA-324)."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.tenant import retention_json
from tempa_api.services import privacy

router = APIRouter(prefix="/v1/tenant", tags=["admin"])

EvidenceReader = Annotated[Principal, Depends(require_any(Permission.EVIDENCE_READ))]


@router.get("/privacy")
def get_privacy(principal: EvidenceReader, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """What the caller's tenant's telemetry keeps (TEMPA-292), for its platform owners and auditors
    (`evidence.read` on the tenant node; an auditor of a part of the tree is refused, and a device login never
    gets it): per node of the live version, telemetry on or off, prompt text and tool details kept or dropped,
    whether the work board names people (with the recorded DPIA or decision), the account policy and the
    decision trail (#678); the retention that applies with the plan's cap; whether the daily purge deletes;
    and the decision trail's plan, retention and count (`decision_trail`). Names no person."""
    check(principal, Permission.EVIDENCE_READ, (principal.tenant_id,))
    tenant = principal.tenant_id
    version, nodes = privacy.nodes(session, tenant, datetime.now(UTC))
    trail = privacy.decision_trail(session, settings, tenant)
    for node in nodes:
        # Without the plan the profile turns it off, whatever the config says (#678).
        node["decision_trail"] = node["decision_trail"] and trail["included"]
    return {
        "tenant": tenant,
        "live_version": version,
        "retention": retention_json(session, settings, tenant),
        "purge": privacy.purge(settings),
        "decision_trail": trail,
        "nodes": nodes,
    }
