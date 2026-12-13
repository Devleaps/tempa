"""Exception requests (TEMPA-278): a developer asks for an exception from one of their denied tool calls, and
an approver on their node turns it into a config draft or declines it.

- **My decisions** come from the decision log (telemetry's `policy.decision` events, Tempa's own
  decisions), only the caller's rows (their pseudonym), denies and asks, with why in words (`reason`, from
  the policy ids, TEMPA-258) and the policy's own reason the harness showed when the CLI logged it
  (`policy_reason`, TEMPA-259: a tool detail, kept only where the repo's profile turns on
  `log_tool_details`, without paths, URLs or quoted values). The log keeps no command, so
  neither does a request: it keeps the decision's tool, verdict, policy ids, node, team, harness and session,
  the requester's reason and the command they propose (their own words, checked like an exception's command).
- **Who decides**: whoever may approve config (`config.approve`) on the requester's node: node admins and team
  leads above it, platform owners. Anyone else gets 403.
- **Make a draft** starts a draft from the live version with one `policy_exceptions` entry on the requester's
  node (or another node within the approver's scope) that waives the decision's policies for the command. The
  draft then follows the normal approval and publish; its author cannot approve it.
- **Dedupe**: one open request per requester, rule (tool and policy ids) and node; asking again returns it
  (a partial unique index, `uq_exception_requests_open`).

`notify` is the one place a request's events (created, drafted, declined, withdrawn) pass; TEMPA-279 sends its
e-mails from there.
"""

import hashlib
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.principal import Path, Permission, Principal, is_within
from tempa_api.config import Settings
from tempa_api.db.models import ConfigDraft, ExceptionRequest, Node, User
from tempa_api.decision_reasons import decision_reason
from tempa_api.services import drafts, notifications
from tempa_api.services.config import live_version
from tempa_api.services.config_store import REGULAR, Bundle, BundleFile
from tempa_api.services.tree import node_paths
from tempa_api.services.work_board import own_pseudonym
from tempa_api.telemetry_store import TelemetryStore
from tempa_config import tree_edit
from tempa_config.model import (
    POLICY_EXCEPTIONS_KEY,
    WAIVABLE_POLICY,
    PolicyException,
    check_exception_command,
)

log = logging.getLogger(__name__)

Event = Literal["created", "drafted", "declined", "withdrawn"]
MAX_REASON = 1000
DECISIONS_DAYS = 30
MAX_DECISIONS = 200
OPEN = "open"

MAX_SHOWN_REASON = 300


def notify(session: Session, request: ExceptionRequest, event: Event) -> None:
    """A request was created or decided: its notification (TEMPA-279) is queued in the caller's transaction,
    so it is committed with the change or not at all."""
    log.info("exception request %s %s (tenant %s)", request.id, event, request.tenant_id)
    notifications.exception_request_event(session, request, event)


# --- my decisions -----------------------------------------------------------------------------------------


def decision_id(row: Mapping[str, Any]) -> str:
    """A stable id for one decision log row: there is no row id in telemetry."""
    key = "|".join([row["at"], row["session_id"] or "", row["tool_name"] or "", ",".join(row["policy_ids"])])
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def waivable(policy_ids: Sequence[str]) -> bool:
    """Whether a policy exception could waive the decision: only policy bundles and the default decision."""
    return bool(policy_ids) and all(re.fullmatch(WAIVABLE_POLICY, p) is not None for p in policy_ids)


def _shown_reason(value: Any) -> str | None:
    """The reason the harness showed, as the CLI logged it (TEMPA-259); None where it was not kept.
    Telemetry is client input: trimmed and capped here too."""
    text = str(value or "").strip()
    return text[:MAX_SHOWN_REASON] or None


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=UTC)


def own_decisions(
    store: TelemetryStore, settings: Settings, principal: Principal, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """The caller's own denies and asks in [start, end), the newest first, each with why in words (from
    the policy ids: the log keeps no message). Rows of anyone else are dropped even when the store returns
    them."""
    own = own_pseudonym(settings, principal)
    if own is None:
        raise HTTPException(503, "TEMPA_TELEMETRY_PSEUDONYM_SECRET is not configured")
    out = []
    for row in store.own_decisions(principal.tenant_id, own, start, end, MAX_DECISIONS):
        if row.get("user_hash") != own:
            continue
        policy_ids = [str(p) for p in row.get("policy_ids") or []]
        row = row | {"policy_ids": policy_ids}
        out.append(
            {
                "id": decision_id(row),
                "at": _at(row["at"]).isoformat(),
                "tool": row["tool_name"] or None,
                "decision": row["decision"],
                "policy_ids": policy_ids,
                "node": row["node"] or None,
                "team": row["team"] or None,
                "harness": row["harness"] or None,
                "session": row["session_id"] or None,
                "policy_reason": _shown_reason(row.get("reason")),
                "exception": waivable(policy_ids),
                "reason": decision_reason(row["decision"], policy_ids),
            }
        )
    return out


def requests_by_decision(session: Session, principal: Principal, ids: Sequence[str]) -> dict[str, Any]:
    """The caller's newest request per decision id, for My decisions."""
    if not ids:
        return {}
    rows = session.scalars(
        select(ExceptionRequest)
        .where(
            ExceptionRequest.tenant_id == principal.tenant_id,
            ExceptionRequest.requester_id == principal.user_id,
            ExceptionRequest.decision_id.in_(list(ids)),
        )
        .order_by(ExceptionRequest.created_at)
    )
    return {r.decision_id: {"id": str(r.id), "status": r.status} for r in rows}


# --- asking ------------------------------------------------------------------------------------------------


def rule_key(tool: str, policy_ids: Sequence[str]) -> str:
    return f"{tool}:{','.join(sorted(set(policy_ids)))}"


def _clean_reason(reason: str) -> str:
    text = reason.strip()
    if not text:
        raise HTTPException(400, "give a reason")
    if len(text) > MAX_REASON:
        raise HTTPException(400, f"the reason is longer than {MAX_REASON} characters")
    return text


def _clean_command(command: str | None) -> str | None:
    if command is None or not command.strip():
        return None
    try:
        return check_exception_command(command)
    except ValueError as exc:
        raise HTTPException(400, f"command: {exc}") from exc


def create(
    session: Session,
    settings: Settings,
    store: TelemetryStore,
    principal: Principal,
    *,
    decision: str,
    at: datetime,
    reason: str,
    command: str | None,
) -> tuple[ExceptionRequest, bool]:
    """Ask for an exception from one of the caller's own decisions (`decision`: its id in My decisions, `at`:
    its time). Returns the request and whether it is new: an open request for the same rule and node is
    returned as it is. 404 for a decision that is not the caller's."""
    text = _clean_reason(reason)
    proposed = _clean_command(command)
    second = at.astimezone(UTC).replace(microsecond=0)
    rows = own_decisions(
        store, settings, principal, second - timedelta(seconds=1), second + timedelta(seconds=2)
    )
    found = next((r for r in rows if r["id"] == decision), None)
    if found is None:
        raise HTTPException(404, "no such decision of yours")
    if not found["exception"]:
        raise HTTPException(
            422, "an exception can only waive policy bundles and the default decision, not this rule"
        )
    if found["node"] is None:
        raise HTTPException(422, "this decision has no node")
    key = rule_key(found["tool"] or "", found["policy_ids"])
    existing = _open(session, principal, key, found["node"])
    if existing is not None:
        return existing, False
    request = ExceptionRequest(
        tenant_id=principal.tenant_id,
        requester_id=principal.user_id,
        decision_id=found["id"],
        decided_at=datetime.fromisoformat(found["at"]),
        tool=found["tool"] or "",
        verdict=found["decision"],
        policy_ids=found["policy_ids"],
        rule_key=key,
        node=found["node"],
        team=found["team"],
        harness=found["harness"],
        session_id=found["session"],
        reason=text,
        command=proposed,
    )
    try:
        with session.begin_nested():
            session.add(request)
            session.flush()
    except IntegrityError:
        # A concurrent ask for the same rule and node won: return that one.
        existing = _open(session, principal, key, found["node"])
        if existing is None:
            raise
        return existing, False
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.EXCEPTION_REQUEST,
        target=str(request.id),
        details={"tool": request.tool, "policy_ids": request.policy_ids, "request_node": request.node},
    )
    notify(session, request, "created")
    session.commit()
    return request, True


def _open(session: Session, principal: Principal, key: str, node: str) -> ExceptionRequest | None:
    return session.scalar(
        select(ExceptionRequest).where(
            ExceptionRequest.tenant_id == principal.tenant_id,
            ExceptionRequest.requester_id == principal.user_id,
            ExceptionRequest.rule_key == key,
            ExceptionRequest.node == node,
            ExceptionRequest.status == OPEN,
        )
    )


def withdraw(session: Session, principal: Principal, request_id: str) -> ExceptionRequest:
    """The requester takes back their own open request. 404 for anyone else's."""
    request = _get(session, principal, request_id, lock=True)
    if request.requester_id != principal.user_id:
        raise HTTPException(404, "no such request of yours")
    _still_open(request)
    _close(session, principal, request, "withdrawn", audit.Action.EXCEPTION_WITHDRAW, {})
    return request


# --- deciding ----------------------------------------------------------------------------------------------


def _get(session: Session, principal: Principal, request_id: str, *, lock: bool = False) -> ExceptionRequest:
    try:
        rid = uuid.UUID(request_id)
    except ValueError:
        raise HTTPException(404, "no such request") from None
    query = select(ExceptionRequest).where(
        ExceptionRequest.tenant_id == principal.tenant_id, ExceptionRequest.id == rid
    )
    request = session.scalar(query.with_for_update() if lock else query)
    if request is None:
        raise HTTPException(404, "no such request")
    return request


def _paths(session: Session, tenant_id: str) -> dict[str, Path]:
    """Node key → path, from the tree of the live version."""
    keys = {
        r.id: r.key for r in session.execute(select(Node.id, Node.key).where(Node.tenant_id == tenant_id))
    }
    return {keys[i]: path for i, path in node_paths(session, tenant_id).items()}


def may_decide(principal: Principal, path: Path | None) -> bool:
    return path is not None and principal.can(Permission.CONFIG_APPROVE, path)


def for_approver(
    session: Session, principal: Principal, request_id: str, *, lock: bool = False
) -> ExceptionRequest:
    """A request the caller may decide: `config.approve` on the requester's node (403 otherwise)."""
    request = _get(session, principal, request_id, lock=lock)
    if not may_decide(principal, _paths(session, principal.tenant_id).get(request.node)):
        raise HTTPException(403, "you may not approve config on this request's node")
    return request


def _still_open(request: ExceptionRequest) -> None:
    if request.status != OPEN:
        raise HTTPException(409, f"the request is {request.status}")


def _close(
    session: Session,
    principal: Principal,
    request: ExceptionRequest,
    status: Literal["drafted", "declined", "withdrawn"],
    action: audit.Action,
    details: dict[str, Any],
) -> None:
    request.status = status
    request.closed_at = datetime.now(UTC)
    if status != "withdrawn":
        request.decided_by = principal.actor
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=action,
        target=str(request.id),
        details={"request_node": request.node, "policy_ids": request.policy_ids} | details,
    )
    notify(session, request, status)
    session.commit()


def decline(session: Session, principal: Principal, request_id: str, reason: str) -> ExceptionRequest:
    """Decline with a reason the requester sees."""
    text = _clean_reason(reason)
    request = for_approver(session, principal, request_id, lock=True)
    _still_open(request)
    request.decline_reason = text
    _close(session, principal, request, "declined", audit.Action.EXCEPTION_DECLINE, {})
    return request


def exception_entry(
    request: ExceptionRequest, command: str | None, waives: Sequence[str] | None
) -> dict[str, Any]:
    """The `policy_exceptions` entry a draft adds: checked like the setting (400 when it does not fit)."""
    chosen = command or request.command
    if not chosen:
        raise HTTPException(400, "give the command the exception allows, for example 'terraform plan:*'")
    entry = {
        "tool": "Bash",
        "command": chosen,
        "waives": list(waives or request.policy_ids),
        "reason": request.reason[:500],
        "request": str(request.id),
    }
    try:
        return PolicyException.model_validate(entry).model_dump(exclude_none=True)
    except ValidationError as exc:
        raise HTTPException(400, f"policy exception: {exc.errors()[0]['msg']}") from exc


def with_exception(bundle: Bundle, node: str, entry: dict[str, Any]) -> Bundle:
    """The tree with `entry` added to the node's `policy_exceptions` (its mode and other entries kept)."""
    files = {f.path: f.data for f in bundle.files}
    modes = {f.path: f.mode for f in bundle.files}
    try:
        current = tree_edit.read_tree(files).get(node).data.get("settings") or {}
        setting = current.get(POLICY_EXCEPTIONS_KEY) if isinstance(current, dict) else None
        setting = setting if isinstance(setting, dict) else {}
        op = tree_edit.SetSetting(
            op="set_setting",
            node=node,
            key=POLICY_EXCEPTIONS_KEY,
            mode=setting.get("mode"),
            add=[*(setting.get("add") or []), entry],
        )
        applied = tree_edit.apply(files, [op])
    except tree_edit.EditError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    return Bundle.of(BundleFile(path, data, modes.get(path, REGULAR)) for path, data in applied.files.items())


def make_draft(
    session: Session,
    principal: Principal,
    request_id: str,
    *,
    node: str | None,
    command: str | None,
    waives: Sequence[str] | None,
) -> tuple[ExceptionRequest, ConfigDraft]:
    """A draft from the live version with a policy exception on `node` (default the requester's node, any
    node where the caller may approve config), linked to the request. The draft must validate (a level above
    may lock policy_exceptions): 422 with the first error otherwise, and nothing is created."""
    request = for_approver(session, principal, request_id, lock=True)
    _still_open(request)
    target = node or request.node
    if not may_decide(principal, _paths(session, principal.tenant_id).get(target)):
        raise HTTPException(403, f"you may not approve config on {target}")
    entry = exception_entry(request, command, waives)
    base = live_version(session, principal.tenant_id)
    if base is None:
        raise HTTPException(409, "nothing is published yet")
    tree = with_exception(drafts.version_bundle(session, base), target, entry)
    model, issues = drafts.validate(principal.tenant_id, tree)
    errors = [i for i in issues if i.level == "error"]
    if model is None or errors:
        message = errors[0].message if errors else "the config does not validate"
        raise HTTPException(422, f"this exception cannot be added on {target}: {message}")
    # Closed before the draft is made: drafts.create commits both at once, so a second approver who waited on
    # the row lock finds the request drafted.
    request.status = "drafted"
    request.closed_at = datetime.now(UTC)
    request.decided_by = principal.actor
    request.draft_node = target
    draft = drafts.create(
        session,
        principal.tenant_id,
        principal.actor,
        f"Exception on {target}: {entry['command']}",
        base,
        tree=tree,
        origin={"source": "exception_request", "request": str(request.id)},
        description=f"From exception request {request.id}: waives {', '.join(entry['waives'])}.",
    )
    request.draft_id = draft.id
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.EXCEPTION_DRAFT,
        target=str(request.id),
        details={
            "request_node": request.node,
            "policy_ids": request.policy_ids,
            "draft": str(draft.id),
            "node": target,
            "waives": entry["waives"],
        },
    )
    notify(session, request, "drafted")
    session.commit()
    return request, draft


# --- lists -------------------------------------------------------------------------------------------------


def request_json(
    session: Session, request: ExceptionRequest, *, requester: str | None = None
) -> dict[str, Any]:
    draft = session.get(ConfigDraft, request.draft_id) if request.draft_id else None
    return {
        "id": str(request.id),
        "status": request.status,
        "requester": requester,
        "decision": {
            "id": request.decision_id,
            "at": request.decided_at.isoformat(),
            "tool": request.tool,
            "decision": request.verdict,
            "policy_ids": request.policy_ids,
            "node": request.node,
            "team": request.team,
            "harness": request.harness,
        },
        "reason": request.reason,
        "command": request.command,
        "decided_by": request.decided_by,
        "decline_reason": request.decline_reason,
        "draft": (
            {"id": str(draft.id), "status": draft.status, "title": draft.title, "node": request.draft_node}
            if draft is not None
            else None
        ),
        "created_at": request.created_at.isoformat(),
        "closed_at": request.closed_at.isoformat() if request.closed_at else None,
    }


MAX_LISTED = 200


def mine(session: Session, principal: Principal) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(ExceptionRequest)
        .where(
            ExceptionRequest.tenant_id == principal.tenant_id,
            ExceptionRequest.requester_id == principal.user_id,
        )
        .order_by(ExceptionRequest.created_at.desc())
        .limit(MAX_LISTED)
    )
    return [request_json(session, r, requester=principal.name or principal.email) for r in rows]


def inbox(session: Session, principal: Principal, status: Literal["open", "all"]) -> dict[str, Any]:
    """The requests the caller may decide (config.approve on their node), the newest first, and how many are
    open. Empty for someone who approves nowhere."""
    scopes = principal.scopes(Permission.CONFIG_APPROVE)
    if not scopes:
        return {"open": 0, "requests": []}
    paths = _paths(session, principal.tenant_id)
    query = (
        select(ExceptionRequest, User)
        .join(User, User.id == ExceptionRequest.requester_id)
        .where(ExceptionRequest.tenant_id == principal.tenant_id)
    )
    if status == "open":
        query = query.where(ExceptionRequest.status == OPEN)
    rows = [
        (r, u)
        for r, u in session.execute(query.order_by(ExceptionRequest.created_at.desc())).all()
        if any(is_within(paths.get(r.node, ()), s) for s in scopes) and r.node in paths
    ]
    return {
        "open": sum(1 for r, _ in rows if r.status == OPEN),
        "requests": [request_json(session, r, requester=u.name or u.email) for r, u in rows[:MAX_LISTED]],
    }


def open_count(session: Session, principal: Principal, scopes: list[Path] | None = None) -> int:
    """How many open requests the caller may decide: the inbox's count, for the overview. `scopes` narrows
    it to subtrees where the caller approves (the team hub's node); by default all of them."""
    if scopes is None:
        scopes = principal.scopes(Permission.CONFIG_APPROVE)
    if not scopes:
        return 0
    paths = _paths(session, principal.tenant_id)
    nodes = session.scalars(
        select(ExceptionRequest.node).where(
            ExceptionRequest.tenant_id == principal.tenant_id, ExceptionRequest.status == OPEN
        )
    )
    return sum(1 for n in nodes if n in paths and any(is_within(paths[n], s) for s in scopes))
