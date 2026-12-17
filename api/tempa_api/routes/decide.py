"""POST /v1/decide: one policy decision for one Tempa event, against the caller's profile for its repo; and
GET /v1/policy/wasm/{sha256}: the compiled policies the CLI evaluates locally (TEMPA-123)."""

import time
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response

from tempa_api.auth.deps import PrincipalDep, rate_limited
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.policy_engine import decide
from tempa_api.schema.decision import Decision
from tempa_api.schema.event import TempaEvent
from tempa_api.services import policy_modules
from tempa_api.services.profiles import NoLiveConfig, NotAPerson, RootOnlyDep, effective_for
from tempa_api.services.usage import record_decide

router = APIRouter(prefix="/v1", tags=["policy"])


@router.post("/decide", dependencies=[Depends(rate_limited("decide"))])
def post_decide(
    event: TempaEvent,
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    response: Response,
    root_only: RootOnlyDep = False,
) -> Decision:
    """`X-Tempa-Root-Only: 1` decides with the tenant's root profile (TEMPA-290), like `GET /v1/profile`."""
    started = time.perf_counter()
    now = datetime.now(UTC)
    try:
        effective = effective_for(session, settings, principal, event.repo, event.harness, now, root_only)
    except NoLiveConfig as exc:
        raise HTTPException(503, str(exc)) from exc
    except NotAPerson as exc:
        raise HTTPException(403, str(exc)) from exc
    decision = decide(event, effective.profile, effective.model.policies)
    record_decide(session, settings, principal, now)  # usage metering (TEMPA-072); never fails the call
    response.headers["Server-Timing"] = f"decide;dur={(time.perf_counter() - started) * 1000:.1f}"
    return decision


@router.get(
    "/policy/wasm/{sha256}",
    dependencies=[Depends(rate_limited("profile"))],
    response_class=Response,
    responses={200: {"content": {"application/wasm": {}}}, 404: {"description": "No such module"}},
)
def get_policy_wasm(
    sha256: Annotated[str, Path(pattern="^[0-9a-f]{64}$", description="the module's hex sha256")],
    principal: PrincipalDep,
    session: SessionDep,
) -> Response:
    """The policy module a signed profile names (`policies.wasm.sha256`), of the caller's tenant. Content-
    addressed, so it never changes: the CLI caches it and verifies the hash before loading it."""
    data = policy_modules.read(session, principal.tenant_id, sha256)
    if data is None:
        raise HTTPException(404, "no such policy module")
    return Response(
        data,
        media_type="application/wasm",
        headers={"Cache-Control": "private, max-age=31536000, immutable", "ETag": f'"{sha256}"'},
    )
