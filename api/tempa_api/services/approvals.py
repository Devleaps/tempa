"""Approvals for managed tenants (TEMPA-088): who may publish a draft at which level.

A tenant's `publish_approvals` setting says how many approvals a draft needs: `required`, or per kind of the
draft's **level** (`by_kind`). The level is the node all of the draft's changes lie under, from the semantic
diff against live (`level`, pure): a changed node is its own level, an added or removed node its parent's, a
moved node both parents', and anything tenant-wide (assets, `tenant.yaml`, the step model, library packs, a
file the diff cannot place) the tenant. The deepest node above all of them is the level.

An approval counts when it was given for the draft's current revision (a change makes older ones stale) by
someone with `config.approve` on the level (a role bound to it or above), who never changed the draft
(`ConfigDraft.editors`). Git tenants approve through their pull requests, not here.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.principal import Permission, Principal
from tempa_api.db.models import ConfigDraft, ConfigDraftApproval
from tempa_api.services import notifications, tenant_settings
from tempa_api.services.config import live_model
from tempa_config.model import ConfigModel

MAX_COMMENT = 500


class ApprovalError(Exception):
    """An approval that cannot be given or withdrawn: answered `{"detail", ...extra}` with its status."""

    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


# --- the level (pure) ---------------------------------------------------------------------------------------


def _path(model: ConfigModel, node_id: str | None) -> list[str]:
    if node_id is None or node_id not in model.nodes:
        return [model.tenant.id]
    return list(model.nodes[node_id].path)


def touched(
    old: ConfigModel | None, new: ConfigModel, semantic: dict[str, Any], files: int
) -> list[list[str]]:
    """The paths of the nodes the change is about (see the module docstring). `files` counts the changed
    files: a change with files but no meaning the diff can place is the tenant's."""
    tenant = [new.tenant.id]
    if old is None:
        return [tenant]
    paths: list[list[str]] = []
    assets = any(any(change.values()) for change in semantic["assets"].values())
    packs = any(semantic["packs"].values())
    if semantic["tenant"] or semantic["steps_changed"] or assets or packs:
        paths.append(tenant)
    for node in semantic["nodes"]["added"]:
        paths.append(_path(new, new.nodes[node].parent))
    for node in semantic["nodes"]["removed"]:
        paths.append(_path(old, old.nodes[node].parent))
    for change in semantic["nodes"]["changed"]:
        node = change["node"]
        paths.append(_path(new, node))
        if "parent" in change["fields"]:
            paths.append(_path(old, old.nodes[node].parent))
            paths.append(_path(new, new.nodes[node].parent))
    if not paths and files:
        paths.append(tenant)
    return paths


def level(paths: Sequence[Sequence[str]], tenant: str) -> list[str]:
    """The deepest node above every path: their common prefix (the tenant when there is none)."""
    if not paths:
        return [tenant]
    common = list(paths[0])
    for path in paths[1:]:
        length = 0
        while length < min(len(common), len(path)) and common[length] == path[length]:
            length += 1
        common = common[:length]
    return common or [tenant]


# --- the state of a draft -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Status:
    required: int
    """Approvals the draft needs (0: none)."""
    level: list[str]
    """The node path its changes lie under."""
    kind: str
    approvals: list[ConfigDraftApproval]
    """The live approvals of its current revision."""

    @property
    def missing(self) -> int:
        return max(0, self.required - len(self.approvals))

    def json(self, editors: Sequence[str]) -> dict[str, Any]:
        return {
            "required": self.required,
            "given": len(self.approvals),
            "missing": self.missing,
            "level": self.level[-1],
            "level_path": ".".join(self.level),
            "level_kind": self.kind,
            "approvals": [
                {
                    "approver": a.approver,
                    "comment": a.comment,
                    "at": a.created_at.isoformat() if a.created_at else None,
                }
                for a in self.approvals
            ],
            "authors": list(editors),
        }


def _live_approvals(session: Session, draft: ConfigDraft) -> list[ConfigDraftApproval]:
    return list(
        session.scalars(
            select(ConfigDraftApproval)
            .where(
                ConfigDraftApproval.draft_id == draft.id,
                ConfigDraftApproval.revision == draft.revision,
                ConfigDraftApproval.withdrawn_at.is_(None),
            )
            .order_by(ConfigDraftApproval.created_at)
        )
    )


def status(
    session: Session,
    effective: tenant_settings.Effective,
    draft: ConfigDraft,
    draft_model: ConfigModel | None,
    semantic: dict[str, Any] | None,
    files: int,
) -> Status:
    """What the draft needs and has. Without a policy (or for a draft that is not valid) nothing is needed."""
    policy = effective.publish_approvals
    tenant = draft.tenant_id
    if policy is None or draft_model is None or semantic is None:
        return Status(0, [tenant], "tenant", _live_approvals(session, draft))
    live = live_model(session, tenant)
    path = level(touched(live[1] if live else None, draft_model, semantic, files), tenant)
    kind = draft_model.nodes[path[-1]].kind if path[-1] in draft_model.nodes else "tenant"
    return Status(policy.needed(kind), path, kind, _live_approvals(session, draft))


def is_author(draft: ConfigDraft, actor: str) -> bool:
    authors = {a.lower() for a in (draft.editors or [])} | {
        a.lower() for a in (draft.created_by, draft.updated_by) if a
    }
    return actor.lower() in authors


def refusal(principal: Principal, draft: ConfigDraft, current: Status) -> str | None:
    """Why `principal` may not approve the draft's current revision, or None."""
    if is_author(draft, principal.actor):
        return "you changed this draft: someone who did not approves it"
    if not principal.can(Permission.CONFIG_APPROVE, tuple(current.level)):
        return (
            f"approving this draft needs config.approve on {current.level[-1]} or above (its changes lie "
            f"under {'.'.join(current.level)})"
        )
    return None


# --- changes ------------------------------------------------------------------------------------------------


def approve(
    session: Session, principal: Principal, draft: ConfigDraft, current: Status, comment: str | None
) -> ConfigDraftApproval:
    """Approve the draft's current revision (idempotent: an approval already given is answered as is).
    Audited `config.approve`. The caller has locked the draft and checked it is open and valid."""
    reason = refusal(principal, draft, current)
    if reason is not None:
        raise ApprovalError(403, reason)
    mine = next((a for a in current.approvals if a.approver.lower() == principal.actor.lower()), None)
    if mine is not None:
        return mine
    approval = ConfigDraftApproval(
        tenant_id=draft.tenant_id,
        draft_id=draft.id,
        revision=draft.revision,
        approver=principal.actor,
        comment=(comment or "").strip()[:MAX_COMMENT] or None,
    )
    session.add(approval)
    session.flush()
    audit.record(
        session,
        tenant_id=draft.tenant_id,
        actor=principal.actor,
        action=audit.Action.CONFIG_APPROVE,
        target=str(draft.id),
        node=tuple(current.level),
        details={
            "revision": draft.revision,
            "level": ".".join(current.level),
            "approvals": len(current.approvals) + 1,
            "required": current.required,
        },
    )
    notifications.draft_decided(
        session,
        draft,
        "approved",
        principal.actor,
        f"approved:{approval.id}",
        approvals=len(current.approvals) + 1,
        required=current.required,
    )
    session.commit()
    return approval


def withdraw(
    session: Session, principal: Principal, draft: ConfigDraft, current: Status
) -> ConfigDraftApproval:
    mine = next((a for a in current.approvals if a.approver.lower() == principal.actor.lower()), None)
    if mine is None:
        raise ApprovalError(404, "you have not approved this revision of the draft")
    mine.withdrawn_at = datetime.now(UTC)
    audit.record(
        session,
        tenant_id=draft.tenant_id,
        actor=principal.actor,
        action=audit.Action.CONFIG_APPROVAL_WITHDRAW,
        target=str(draft.id),
        node=tuple(current.level),
        details={"revision": draft.revision},
    )
    session.commit()
    return mine


def publish_details(current: Status) -> dict[str, Any]:
    """What a publish records about its approvals (`config.publish` details)."""
    return {
        "approvals": [a.approver for a in current.approvals],
        "approvals_required": current.required,
        "level": ".".join(current.level),
    }
