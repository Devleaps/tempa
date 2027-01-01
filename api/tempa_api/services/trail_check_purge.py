"""The retention of the decision trail check (docs/trail-check.md): that of pull request trails."""

from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import TrailCheckPull, TrailDeclaration
from tempa_api.services import session_trail


def purge_tenant(session: Session, settings: Settings, tenant: str, now: datetime) -> int:
    """Delete the checks of pull requests nothing was seen of for as long as pull request trails are kept,
    with their results, and the declarations of pull requests that are gone. Audited; commits."""
    days = session_trail.retention(session, settings, tenant).linked
    cutoff = now - timedelta(days=days)
    pulls = session.scalars(
        delete(TrailCheckPull)
        .where(TrailCheckPull.tenant_id == tenant, TrailCheckPull.checked_at < cutoff)
        .returning(TrailCheckPull.id)
    ).all()
    still = select(TrailCheckPull.id).where(
        TrailCheckPull.tenant_id == TrailDeclaration.tenant_id,
        TrailCheckPull.repo == TrailDeclaration.repo,
        TrailCheckPull.number == TrailDeclaration.number,
    )
    declarations = session.scalars(
        delete(TrailDeclaration)
        .where(TrailDeclaration.tenant_id == tenant, TrailDeclaration.created_at < cutoff, ~still.exists())
        .returning(TrailDeclaration.id)
    ).all()
    gone = len(pulls) + len(declarations)
    if gone:
        audit.record(
            session,
            tenant_id=tenant,
            actor=session_trail.PURGE_ACTOR,
            action=audit.Action.DECISION_TRAIL_PURGE,
            target=tenant,
            channel="job",
            details={"retention_days": days, "checks": len(pulls), "declarations": len(declarations)},
        )
    session.commit()
    return gone
