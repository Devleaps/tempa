"""A person's own notification settings (TEMPA-279): `GET` and `PUT /v1/me/notifications`.

Anyone signed in as a person (not a config token, 403); only their own settings in the current tenant. Which
kinds there are, who gets them and how the job sends them: `services/notifications.py`.
"""

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from tempa_api import audit
from tempa_api.db import SessionDep
from tempa_api.mail import MailTransportDep
from tempa_api.routes.fleet import PersonDep, own_user
from tempa_api.services import notifications
from tempa_api.services.notifications import DAYS, Kind

router = APIRouter(prefix="/v1/me", tags=["notifications"])

Day = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class NotificationChange(BaseModel):
    """Absent leaves a setting as it is, `null` returns it to the default of the person's roles."""

    model_config = ConfigDict(extra="forbid")

    kinds: dict[Kind, bool | None] | None = Field(
        default=None, description="per kind: true on, false off, null back to the default of your roles"
    )
    digest_day: Day | None = Field(
        default=None, description="the weekly digest's day (Europe/Amsterdam); null back to Monday"
    )


@router.get("/notifications")
def my_notifications(
    principal: PersonDep, session: SessionDep, transport: MailTransportDep
) -> dict[str, Any]:
    """Your notification settings: per kind whether you can get it here, its default for your roles and
    whether it is on; your digest day; and whether this installation sends mail at all."""
    user = own_user(session, principal)
    setting = notifications.setting_of(session, user)
    return notifications.settings_json(principal, setting, transport is not None)


@router.put("/notifications")
def set_my_notifications(
    body: NotificationChange,
    principal: PersonDep,
    session: SessionDep,
    transport: MailTransportDep,
) -> dict[str, Any]:
    """Change your notification settings. A kind you cannot get with your roles is refused (400). Audited
    `notification.settings_change` when something changed."""
    user = own_user(session, principal)
    for kind, value in (body.kinds or {}).items():
        if value is True and not notifications.available(kind, principal):
            raise HTTPException(400, f"{kind.value}: your roles do not get these mails")
    given = "digest_day" in body.model_fields_set
    day = DAYS.index(body.digest_day) if body.digest_day is not None else None
    setting, changed = notifications.change(session, user, body.kinds, day, given)
    if changed:
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=audit.Action.NOTIFICATION_SETTINGS,
            details=changed,
        )
    session.commit()
    return notifications.settings_json(principal, setting, transport is not None)
