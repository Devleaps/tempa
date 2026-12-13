"""Pull requests from drafts for Git tenants (TEMPA-089): what a draft's branch is called, what its commit
and pull request say, and which pull request a draft has (from the audit log, the one record of it).

The route (`routes/pull_requests.py`) merges the draft's change onto the config branch's head, pushes the
branch with the source's credentials and opens the pull request through the GitHub App when the tenant uses
it, else answers the host's page to open one.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.db.models import AuditLog, ConfigDraft

MAX_TITLE = 200


def branch_name(prefix: str, draft: ConfigDraft) -> str:
    """`<prefix>draft-<first 8 of the id>-r<revision>`: one branch per revision, so a changed draft is a new
    pull request and an unchanged one is the same."""
    return f"{prefix}draft-{str(draft.id)[:8]}-r{draft.revision}"


def title_of(draft: ConfigDraft, title: str | None) -> str:
    return ((title or "").strip() or draft.title)[:MAX_TITLE]


def body_of(draft: ConfigDraft, actor: str, summary: dict[str, int]) -> str:
    changes = ", ".join(f"{n} {kind}" for kind, n in summary.items() if n) or "no file changes"
    description = f"\n\n{draft.description}" if draft.description else ""
    return (
        f"Opened from Tempa draft {draft.id} (revision {draft.revision}) by {actor}: {changes}."
        f"{description}\n\nThe `tempa/config` check validates it; merging it publishes it."
    )


def latest(session: Session, draft: ConfigDraft) -> dict[str, Any] | None:
    """The draft's newest pull request as its `config.pull_request` audit entry recorded it, or None."""
    entry = session.scalar(
        select(AuditLog)
        .where(
            AuditLog.tenant_id == draft.tenant_id,
            AuditLog.action == str(audit.Action.CONFIG_PULL_REQUEST),
            AuditLog.target == str(draft.id),
        )
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    if entry is None:
        return None
    keys = ("branch", "sha", "url", "number", "compare_url", "revision", "base", "error")
    return {k: entry.details.get(k) for k in keys} | {"at": entry.at.isoformat(), "by": entry.actor}
