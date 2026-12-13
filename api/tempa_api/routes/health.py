from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep

router = APIRouter(tags=["health"])


def rls_mode(session: Session) -> str:
    """Whether row-level security applies to the role tempa-api connects as (TEMPA-051): a superuser or
    BYPASSRLS role skips every policy, so it reads `bypassed`. Raises SQLAlchemyError when the database does
    not answer."""
    bypass = session.scalar(
        text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
    )
    return "bypassed" if bypass else "enforced"


def db_role(session: Session) -> str:
    """Whether tempa-api connects as the schema owner (TEMPA-172): `owner` when its role owns (or is a member
    of the owner of) a table, which could switch off row-level security or drop the audit triggers; `app`
    for the separate app role with row grants only."""
    owner = session.scalar(
        text(
            "SELECT coalesce(bool_or(pg_has_role(current_user, tableowner, 'MEMBER')), false) "
            "FROM pg_tables WHERE schemaname = 'public'"
        )
    )
    return "owner" if owner else "app"


@router.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness: the process is up."""
    return {"status": "ok"}


def readiness(session: Session) -> dict[str, str]:
    """What tempa-api depends on to serve, each `ok` or `down`: the components of `/readyz`, which the public
    status page (TEMPA-131) shows as the API's own state. Never raises."""
    try:
        rls_mode(session)
    except SQLAlchemyError:
        session.rollback()
        return {"database": "down"}
    return {"database": "ok"}


@router.get("/readyz")
def readyz(session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """Readiness: the database answers; `components` is what the public status page reads (TEMPA-131).

    Public, so it says nothing more (TEMPA-232): whether row-level security applies (`rls_mode`) and whether
    tempa-api connects as the schema owner (`db_role`, TEMPA-172) are at `GET /v1/operator/health`, and here
    only with `TEMPA_READYZ_DETAILS` (the local stack and CI)."""
    components = readiness(session)
    if "down" in components.values():
        raise HTTPException(status_code=503, detail="database unavailable")
    if settings.readyz_details:
        return {
            "status": "ready",
            "rls": rls_mode(session),
            "db_role": db_role(session),
            "components": components,
        }
    return {"status": "ready", "components": components}
