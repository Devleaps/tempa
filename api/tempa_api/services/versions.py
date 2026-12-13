"""Config versions you can inspect: where each came from, who brought it in, and what changed between two.

- **Origin**, derived on read from the version's `source` and the draft that published it: `git` (a Git sync,
  GitHub or any Git URL), `draft` (published from a draft in tempa-web or over MCP), `pack` (a draft a library
  pack subscription, update or unsubscribe made, TEMPA-118), `upload` (an uploaded package, TEMPA-082) or
  `import` (the config branch's head taken over into managed mode).
- **Provenance** for a page of versions in two queries: the draft each was published from, and the newest
  rollback that made it live again (from the audit log; a rollback makes an existing version live, it does
  not create one).
- **Compare** two versions: per file added, removed or changed with text diffs, and what that means for the
  nodes, settings and assets, as a draft's diff (`drafts.file_diffs`, `drafts.semantic_diff`).
"""

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.db.models import AuditLog, ConfigDraft, ConfigVersion
from tempa_api.services import drafts
from tempa_api.services.config import live_version, model_of

GIT_SOURCES = ("github", "git")
DRAFT_SOURCES = ("ui", "mcp")
PUBLISHED = ("live", "superseded")


def origin_of(source: str, draft_origin: Mapping[str, Any] | None) -> str:
    """What brought a version in: `git`, `draft`, `pack`, `upload` or `import` (another source as it is)."""
    if source in GIT_SOURCES:
        return "git"
    if source in DRAFT_SOURCES:
        pack = isinstance(draft_origin, Mapping) and draft_origin.get("source") == "pack"
        return "pack" if pack else "draft"
    return source


def _draft_json(draft: ConfigDraft) -> dict[str, Any]:
    origin = draft.origin if isinstance(draft.origin, dict) else None
    pack = (
        {k: origin.get(k) for k in ("kind", "pack", "version")}
        if origin is not None and origin.get("source") == "pack"
        else None
    )
    return {"id": str(draft.id), "title": draft.title, "status": draft.status, "pack": pack}


def provenance(
    session: Session, tenant_id: str, versions: Sequence[ConfigVersion]
) -> dict[uuid.UUID, dict[str, Any]]:
    """Per version: `origin`, `draft` (the draft it was published from, or None) and `rolled_back` (the newest
    rollback to it: `by` and `at`, or None)."""
    ids = [v.id for v in versions]
    published_from = {
        d.published_version_id: d
        for d in session.scalars(
            select(ConfigDraft).where(
                ConfigDraft.tenant_id == tenant_id, ConfigDraft.published_version_id.in_(ids)
            )
        )
    }
    rollbacks: dict[str, dict[str, Any]] = {}
    rows = session.scalars(
        select(AuditLog)
        .where(
            AuditLog.tenant_id == tenant_id,
            AuditLog.action == audit.Action.CONFIG_ROLLBACK,
            AuditLog.target.in_({v.source_ref for v in versions}),
        )
        .order_by(AuditLog.id.desc())
    )
    for row in rows:
        version = str((row.details or {}).get("version") or "")
        if version and version not in rollbacks:
            rollbacks[version] = {"by": row.actor, "at": row.at.isoformat()}
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for v in versions:
        draft = published_from.get(v.id)
        out[v.id] = {
            "origin": origin_of(v.source, draft.origin if draft is not None else None),
            "draft": _draft_json(draft) if draft is not None else None,
            "rolled_back": rollbacks.get(str(v.id)),
        }
    return out


def previous_published(session: Session, version: ConfigVersion) -> ConfigVersion | None:
    """The newest version of the tenant made before `version` that was ever published."""
    return session.scalar(
        select(ConfigVersion)
        .where(
            ConfigVersion.tenant_id == version.tenant_id,
            ConfigVersion.status.in_(PUBLISHED),
            ConfigVersion.created_at < version.created_at,
        )
        .order_by(ConfigVersion.created_at.desc())
        .limit(1)
    )


def against_version(session: Session, version: ConfigVersion, against: str | None) -> ConfigVersion | None:
    """What `version` is compared with for `against`: `previous` (the default) or `live`; the caller resolves
    any other ref. None: nothing before it (everything in it is new)."""
    if against == "live":
        return live_version(session, version.tenant_id)
    return previous_published(session, version)


def compare(session: Session, version: ConfigVersion, against: ConfigVersion | None) -> dict[str, Any]:
    """`version` against `against` (None: the empty tree): files with text diffs and, when both versions
    validated (have a model), what changes in nodes, settings and assets."""
    files = drafts.file_diffs(
        drafts.version_bundle(session, against), drafts.version_bundle(session, version)
    )
    new_model = model_of(version) if version.snapshot is not None else None
    old_ok = against is None or against.snapshot is not None
    old_model = model_of(against) if against is not None and against.snapshot is not None else None
    return {
        "version": drafts.version_ref(version),
        "against": drafts.version_ref(against),
        "summary": {s: sum(1 for f in files if f["status"] == s) for s in ("added", "removed", "changed")},
        "files": files,
        "semantic": drafts.semantic_diff(old_model, new_model) if new_model is not None and old_ok else None,
    }
