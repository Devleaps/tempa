"""A partner's client's branding (#676), `services/branding.py`.

- `GET /v1/branding/{tenant}` and `GET /v1/branding/{tenant}/assets/{asset}`: public, for tempa-web's sign-in,
  invite and choose-tenant pages before (or around) a sign-in, and for the images everywhere. 404 for a tenant
  without branding, whether it exists or not. Read through a session bound to that tenant.
- `GET /v1/tenant/branding`: the caller's own tenant's branding (null without), for the console shell.

A partner sets its clients' branding through the cloud module (`PUT|DELETE /v1/partner/clients/{id}/branding`,
TEMPA-325).
"""

import hashlib
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.deps import PrincipalDep
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Tenant
from tempa_api.services import branding, lifecycle
from tempa_api.services.tenant_list import tenant_session
from tempa_api.services.tenant_status import DELETING

router = APIRouter(tags=["branding"])

ASSET_CACHE = "public, max-age=300"
"""Images change rarely; tempa-web adds the branding's `version` to their URL, so a new one shows at once."""


def _live(session: Session, tenant_id: str) -> bool:
    """The tenant exists and is not being deleted; `session` is bound to it."""
    status = session.scalar(select(Tenant.status).where(Tenant.id == tenant_id))
    return status is not None and status != DELETING


def _branded_tenant(settings: SettingsDep, tenant_id: str) -> dict[str, Any]:
    """The tenant's branding for anyone, through a session bound to it; 404 without one, for an unknown
    tenant and for one being deleted alike."""
    if not lifecycle.TENANT_ID.match(tenant_id):
        raise HTTPException(404, "no branding")
    with tenant_session(settings, tenant_id) as session:
        found = branding.of_tenant(session, tenant_id) if _live(session, tenant_id) else None
    if found is None:
        raise HTTPException(404, "no branding")
    return found


@router.get("/v1/branding/{tenant_id}")
def public_branding(tenant_id: str, settings: SettingsDep) -> dict[str, Any]:
    """A tenant's branding (display name, colours with the derived theme, which images it has, `version`,
    `powered_by`), without signing in: the sign-in page shows it once the tenant is known. No person, no
    config. 404 without branding."""
    found = _branded_tenant(settings, tenant_id)
    found.pop("updated_at", None)
    return found


@router.get("/v1/branding/{tenant_id}/assets/{asset}", response_class=Response)
def branding_asset(tenant_id: str, asset: str, request: Request, settings: SettingsDep) -> Response:
    """One image of a tenant's branding (`logo-light`, `logo-dark` or `favicon`) with its content type (PNG
    or WebP, from its own bytes), `nosniff`, an ETag and a short public cache. 404 without it."""
    name = branding.ASSET_PATHS.get(asset)
    if name is None or not lifecycle.TENANT_ID.match(tenant_id):
        raise HTTPException(404, "no such image")
    with tenant_session(settings, tenant_id) as session:
        found = branding.asset_of(session, tenant_id, name) if _live(session, tenant_id) else None
    if found is None:
        raise HTTPException(404, "no such image")
    data, kind = found
    etag = f'"{hashlib.sha256(data).hexdigest()[:32]}"'
    headers = {
        "Cache-Control": ASSET_CACHE,
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
        "Cross-Origin-Resource-Policy": "same-site",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type=kind, headers=headers)


@router.get("/v1/tenant/branding")
def tenant_branding(principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """The caller's tenant's branding, set by its partner, for everyone signed in to it; `branding` is null
    for a tenant without (it looks as Tempa does). Read-only: only the partner changes it."""
    return {"tenant": principal.tenant_id, "branding": branding.of_tenant(session, principal.tenant_id)}
