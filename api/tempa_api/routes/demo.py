"""Demo mode on dev (TEMPA-040, docs/demo.md): device tokens for fictional users, for the demo orchestrator.

Only with TEMPA_DEMO_USERS set (never on prd: tempa-api refuses to start with it on a production host);
otherwise every route here answers 404. Callers present TEMPA_DEMO_KEY as a bearer token. The demo lives in
the home tenant (`tempa_api.tenancy`).
"""

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Device, RefreshToken
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.device import _tokens, now
from tempa_api.services import demo
from tempa_api.tenancy import home_tenant

router = APIRouter(prefix="/v1/demo", tags=["demo"])


def _check(settings: Settings, session: Session, authorization: str | None) -> None:
    """Demo key or nothing; then the request works in the home tenant, where the demo lives."""
    if not settings.demo_users:
        raise HTTPException(404, "Not Found")
    if settings.demo_key is None:
        raise HTTPException(503, "TEMPA_DEMO_KEY is not configured")
    expected = f"Bearer {settings.demo_key.get_secret_value()}"
    if not authorization or not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401, "invalid demo key")
    bind_tenant(session, home_tenant(settings))


class DemoDeviceRequest(BaseModel):
    user: str
    device_name: str | None = Field(default=None, max_length=100)
    os: str | None = Field(default=None, max_length=64)


@router.post("/devices")
def demo_device(
    body: DemoDeviceRequest,
    settings: SettingsDep,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """A new device for a configured demo user, with the same tokens the device flow returns."""
    _check(settings, session, authorization)
    wanted = demo.find(settings, body.user)
    if wanted is None:
        raise HTTPException(422, f"'{body.user}' is not a demo user (TEMPA_DEMO_USERS)")
    try:
        user = demo.ensure_user(session, home_tenant(settings), wanted)
    except demo.DemoTeamMissing as exc:
        raise HTTPException(409, str(exc)) from exc
    device = Device(
        user_id=user.id, name=body.device_name or f"demo-{wanted.id}", os=body.os, last_seen_at=now()
    )
    session.add(device)
    session.flush()
    tokens = _tokens(settings, session, device, user)
    audit.record(
        session,
        tenant_id=user.tenant_id,
        actor=user.email,
        action=audit.Action.DEVICE_LOGIN,
        target=str(device.id),
        channel="demo",
        details={"device_name": device.name, "os": device.os, "demo": True},
    )
    session.commit()
    return tokens | {"demo": True}


@router.post("/revoke")
def revoke_demo_devices(
    settings: SettingsDep, session: SessionDep, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    """Revoke every demo device (the demo reset). Real users' devices are never touched."""
    _check(settings, session, authorization)
    tenant_id = home_tenant(settings)
    users = {u.id: u for u in demo.demo_users(session, tenant_id)}
    devices = (
        session.scalars(select(Device).where(Device.user_id.in_(users), Device.revoked_at.is_(None))).all()
        if users
        else []
    )
    for device in devices:
        device.revoked_at = now()
        session.execute(delete(RefreshToken).where(RefreshToken.device_id == device.id))
        audit.record(
            session,
            tenant_id=tenant_id,
            actor="tempa:demo",
            action=audit.Action.DEVICE_REVOKE,
            target=str(device.id),
            channel="demo",
            details={"user": users[device.user_id].email, "device_name": device.name, "demo": True},
        )
    session.commit()
    return {"revoked": len(devices)}
