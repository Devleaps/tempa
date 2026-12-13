"""POST /v1/telemetry/token: the CLI trades its device token for a short-lived OTLP token."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from tempa_api.auth.deps import PrincipalDep
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Tenant
from tempa_api.profile import work_board_visibility
from tempa_api.services import retention as applied_retention
from tempa_api.services.profiles import NoLiveConfig, RootOnlyDep, effective_for
from tempa_api.services.tenant_settings import LimitKey, stored_platform
from tempa_api.telemetry.token import TelemetryClaims, mint

router = APIRouter(prefix="/v1/telemetry", tags=["telemetry"])


class TokenRequest(BaseModel):
    repo: str | None = None
    """Git remote of the session's working directory, so node and opt-ins follow the repo."""
    harness: Literal["claude-code", "codex", "gemini-cli", "copilot", "antigravity"] = "claude-code"


def ingest_per_minute_of(
    tenant_settings: Mapping[str, Any], limits: Mapping[LimitKey, int] | None = None
) -> int | None:
    """The tenant's ingest quota override, None when unset or malformed: `ingest_per_minute` in the platform
    settings' `limits` (TEMPA-056, the operator's), else TEMPA-054's `telemetry.ingest_per_minute` in the
    config-owned settings (which a publish of the config repo now replaces, TEMPA-052)."""
    if limits and "ingest_per_minute" in limits:
        return limits["ingest_per_minute"]
    telemetry = tenant_settings.get("telemetry")
    value = telemetry.get("ingest_per_minute") if isinstance(telemetry, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


@router.post("/token")
def telemetry_token(
    body: TokenRequest,
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    root_only: RootOnlyDep = False,
) -> dict[str, Any]:
    if root_only:
        # The root rule (TEMPA-290): the tenant may not own the repo, so nothing about it is collected.
        raise HTTPException(403, "no telemetry for a repo served by the root rule (strict mode)")
    if principal.device_id is None:
        raise HTTPException(400, "telemetry tokens are issued to devices; log in with tempa login")
    if settings.telemetry_token_secret is None:
        raise HTTPException(503, "TEMPA_TELEMETRY_TOKEN_SECRET is not configured")
    now = datetime.now(UTC)
    try:
        effective = effective_for(session, settings, principal, body.repo, body.harness, now)
    except NoLiveConfig as exc:
        raise HTTPException(503, str(exc)) from exc
    profile, model = effective.profile, effective.model
    chain = model.ancestors(profile.node.id)
    team = next((n.id for n in reversed(chain) if n.kind == "team"), None)
    tenant = session.get(Tenant, principal.tenant_id)
    tenant_settings: Mapping[str, Any] = (tenant.settings if tenant else None) or {}
    claims = TelemetryClaims(
        sub=str(principal.device_id),
        tenant=principal.tenant_id,
        user=str(principal.user_id),
        node=profile.node.id,
        node_path=profile.node.path,
        team=team,
        profile_version=profile.version,
        content=profile.telemetry.log_prompts or profile.telemetry.log_tool_details,
        prompts=profile.telemetry.log_prompts,
        tool_details=profile.telemetry.log_tool_details,
        # Never longer than the plan (TEMPA-285): no fallback without the cap, or a failure would keep more.
        retention=applied_retention.telemetry_retention(session, settings, principal.tenant_id),
        work_board="named" if work_board_visibility(profile) == "named" else "team",
        ingest_per_minute=ingest_per_minute_of(
            tenant_settings, stored_platform(tenant.platform_settings if tenant else None).limits
        ),
    )
    ttl = timedelta(seconds=settings.telemetry_token_ttl_seconds)
    token = mint(
        claims,
        secret=settings.telemetry_token_secret.get_secret_value(),
        issuer=settings.public_url.rstrip("/"),
        ttl=ttl,
        now=now,
    )
    return {
        "token": token,
        "expires_at": (now + ttl).isoformat(),
        "otel_endpoint": settings.otel_endpoint.rstrip("/"),
        "headers": {"Authorization": f"Bearer {token}"},
        "telemetry": profile.telemetry.model_dump(),
    }
