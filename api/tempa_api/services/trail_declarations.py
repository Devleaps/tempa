"""What people declared about commits without a decision trail (docs/trail-check.md): reading it. Making one
is `services.trail_check.declare`'s."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from tempa_api.db.models import TrailDeclaration


def declarations_of(
    session: Session, tenant: str, repo: str, commits: Sequence[str]
) -> dict[str, TrailDeclaration]:
    """Per commit the first declaration that names it. It counts wherever that very commit goes in the repo,
    and for no other commit."""
    if not commits:
        return {}
    rows = session.scalars(
        select(TrailDeclaration)
        .where(
            TrailDeclaration.tenant_id == tenant,
            TrailDeclaration.repo == repo,
            or_(*(TrailDeclaration.commits.contains([sha]) for sha in commits)),
        )
        .order_by(TrailDeclaration.created_at)
    )
    wanted, found = set(commits), dict[str, TrailDeclaration]()
    for row in rows:
        for sha in wanted.intersection(row.commits):
            found.setdefault(sha, row)
    return found


def declaration_json(row: TrailDeclaration) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "kind": row.kind,
        "reason": row.reason,
        "commits": row.commits,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
    }
