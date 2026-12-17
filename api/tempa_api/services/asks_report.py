"""The asks report (#679): which tool calls Tempa asked developers about, how they answered, and which asks to
turn into an allow or a deny.

- **What was asked**: the CLI logs every ask with its rule (`policy_ids`) and the call's shape
  (`command_shape`: `gh api`, `mcp:github:create_issue`, `Write path:home`; never an argument, a value or a
  file name). The harness logs the developer's answer as its own decision; the telemetry store pairs the two
  (`TelemetryStore.asks`; on ClickHouse `tempa_asks_between` in deploy/clickhouse/views.sql, from their
  rollups): approved, rejected, abandoned, or pending while the developer may still answer.
- **The report** ranks the asks per rule and shape in the period, with the developers and teams who got them,
  the approval rate (approved of the answered and abandoned ones) and the count in the period before (the
  trend), for the viewer's part of the tree (`kpi.read`, as the policy_decisions KPI). Counts only: no row
  names a developer.
- **Suggestions** (`suggest`, pure, `THRESHOLDS`): approved at least 95% of the time by at least three
  developers over at least ten asks → allow (a policy exception for the command), or a narrower allow when the
  shape is only a program or reaches outside the repo; rejected or abandoned at least half of the time over at
  least ten asks → deny (a permission rule), with guidance for the agent; three or more open exception
  requests for the rule → look at the rule.
- **Draft this change** (`make_draft`, `config.edit` on the tenant node, as a draft's files): a config draft
  from the live version with the change on a node, tested at once with the policy test runner on the recorded
  shape. It never publishes: the draft follows the normal approval and publish.
"""

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Path, Principal, is_within
from tempa_api.db.models import ConfigDraft, ExceptionRequest, Node
from tempa_api.services import drafts
from tempa_api.services.config import live_version
from tempa_api.services.config_store import REGULAR, Bundle, BundleFile
from tempa_api.services.exception_requests import waivable
from tempa_api.services.tree import node_paths
from tempa_api.telemetry.processing import SHAPE
from tempa_api.telemetry_store import TelemetryStore
from tempa_api.tool_kinds import CLAUDE_CODE_TOOL_KINDS
from tempa_config import tree_edit
from tempa_config.model import PERMISSIONS_KEY, POLICY_EXCEPTIONS_KEY, PolicyException
from tempa_config.samples import Sample

Kind = Literal["allow", "narrow_allow", "deny", "review"]
MAX_ROWS = 200
ANSWER_WINDOW_MINUTES = 15
"""How long after an ask the harness's decision counts as its answer (views.sql, `tempa_asks_between`)."""


@dataclass(frozen=True)
class Thresholds:
    """When an ask becomes a suggestion. Documented in docs/kpis.md#asks."""

    min_asks: int = 10
    """Asks in the period before any allow or deny is suggested."""
    allow_rate: float = 0.95
    """Approved share of the answered (and abandoned) asks for an allow."""
    min_developers: int = 3
    """Different developers who approved it, for an allow."""
    deny_rate: float = 0.5
    """Rejected and abandoned share for a deny."""
    min_exception_requests: int = 3
    """Open exception requests for the rule before it is worth a look."""


THRESHOLDS = Thresholds()

# --- shapes ------------------------------------------------------------------------------------------------

PATH = re.compile(r" path:(absolute|home|outside-repo|repo-relative)$")
SHELL_TOOLS = frozenset({"Bash", "bash", "shell", "local_shell", "exec_command", "run_shell_command"})
"""Shell tools as harnesses name them: Claude Code, Copilot, Codex, Gemini CLI."""
SCRIPT = "<script>"


@dataclass(frozen=True)
class Shape:
    kind: Literal["shell", "mcp", "tool"]
    words: tuple[str, ...]
    """A shell command's program and subcommands; an MCP call's server and tool; a tool's name."""
    path: str | None
    """The path class, None without one."""
    chained: bool = False
    """A chain or pipeline of commands: no one command to allow or deny."""


def parse_shape(shape: str, tool_name: str) -> Shape | None:
    """What a recorded shape names; None for one without a shape (an older CLI) or outside the format."""
    if not shape or not SHAPE.fullmatch(shape):
        return None
    if shape.startswith("mcp:"):
        _, server, tool = shape.split(":", 2)
        return Shape("mcp", (server, tool), None)
    chained = " + " in shape
    first = shape.split(" + ")[0]
    match = PATH.search(first)
    words = tuple(first[: match.start()].split(" ") if match else first.split(" "))
    shell = tool_name in SHELL_TOOLS or CLAUDE_CODE_TOOL_KINDS.get(tool_name) == "shell"
    return Shape("shell" if shell else "tool", words, match.group(1) if match else None, chained)


def exception_command(shape: Shape) -> str | None:
    """The policy exception's command for a shell shape (`gh api:*`); None where it cannot be one."""
    if shape.kind != "shell" or shape.chained or shape.words[0] == SCRIPT:
        return None
    return " ".join(shape.words) + ":*"


def permission_rule(shape: Shape) -> str | None:
    """Claude Code's permission rule for the shape: `Bash(git push:*)`, `mcp__github__create_issue`."""
    if shape.kind == "mcp":
        server, tool = shape.words
        return f"mcp__{server.replace('/', '__')}__{tool}"
    command = exception_command(shape)
    return f"Bash({command})" if command else None


def sample_command(shape: Shape) -> str | None:
    """The recorded shape as a command for the policy test runner: its words, without arguments."""
    return " ".join(shape.words) if exception_command(shape) else None


# --- suggestions -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Suggestion:
    kind: Kind
    reason: str
    guidance: str | None = None
    change: dict[str, Any] | None = None
    """What `Draft this change` would add; None where no config change can do it."""

    def json(self) -> dict[str, Any]:
        return asdict(self)


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def allow_change(policies: Sequence[str], shape: Shape | None) -> dict[str, Any] | None:
    """A policy exception for the shape's command that waives the rule's policies; None where an exception
    cannot do it (not a single shell command, or a rule Tempa itself enforces)."""
    command = exception_command(shape) if shape else None
    if command is None or not waivable(policies):
        return None
    return {"setting": POLICY_EXCEPTIONS_KEY, "command": command, "waives": sorted(set(policies))}


def deny_change(shape: Shape | None) -> dict[str, Any] | None:
    rule = permission_rule(shape) if shape else None
    return {"setting": PERMISSIONS_KEY, "deny": rule} if rule else None


def suggest(row: Mapping[str, Any], open_requests: int, t: Thresholds = THRESHOLDS) -> list[Suggestion]:
    """The suggestions for one report row (its counts, `policies` and `command_shape`). Pure."""
    out: list[Suggestion] = []
    policies: list[str] = list(row["policies"])
    shape = parse_shape(row["command_shape"], row.get("tool_name") or "")
    decided = row["approved"] + row["rejected"] + row["abandoned"]
    approval = _rate(row["approved"], decided)
    said_no = _rate(row["rejected"] + row["abandoned"], decided)
    enough = decided >= t.min_asks
    approvers = row["approving_developers"]
    if enough and approval is not None and approval >= t.allow_rate and approvers >= t.min_developers:
        narrow = shape is None or len(shape.words) < 2 or shape.path not in (None, "repo-relative")
        reason = f"approved {round(approval * 100)}% of {decided} times by {approvers} developers"
        out.append(
            Suggestion(
                "narrow_allow" if narrow else "allow",
                reason + (": allow a narrower command than the shape" if narrow else ""),
                change=allow_change(policies, shape),
            )
        )
    if enough and said_no is not None and said_no >= t.deny_rate:
        what = " ".join(shape.words) if shape else "this call"
        out.append(
            Suggestion(
                "deny",
                f"rejected or abandoned {round(said_no * 100)}% of {decided} times",
                guidance=(
                    f"Developers turn down {what}: deny it, and tell the agent in the policy's reason what "
                    "to do instead."
                ),
                change=deny_change(shape),
            )
        )
    if open_requests >= t.min_exception_requests:
        out.append(Suggestion("review", f"{open_requests} open exception requests for this rule"))
    return out


# --- the report ------------------------------------------------------------------------------------------


def _key(policies: Sequence[str]) -> str:
    return ",".join(sorted(set(policies)))


def open_requests(session: Session, tenant_id: str, scopes: Sequence[Path]) -> dict[str, list[str]]:
    """The open exception requests on nodes inside the scopes, per rule (the sorted policy ids)."""
    keys = {
        r.id: r.key for r in session.execute(select(Node.id, Node.key).where(Node.tenant_id == tenant_id))
    }
    by_key = {keys[i]: path for i, path in node_paths(session, tenant_id).items() if i in keys}
    out: dict[str, list[str]] = {}
    rows = session.scalars(
        select(ExceptionRequest)
        .where(ExceptionRequest.tenant_id == tenant_id, ExceptionRequest.status == "open")
        .order_by(ExceptionRequest.created_at.desc())
    )
    for request in rows:
        path = by_key.get(request.node)
        if path is None or not any(is_within(path, s) for s in scopes):
            continue
        out.setdefault(_key([str(p) for p in request.policy_ids]), []).append(str(request.id))
    return out


COUNTS = (
    "asks",
    "previous_asks",
    "approved",
    "rejected",
    "abandoned",
    "pending",
    "developers",
    "approving_developers",
    "teams",
)


def _trend(asks: int, previous: int) -> float | None:
    return round((asks - previous) / previous, 4) if previous else None


def report_rows(
    raw: Sequence[Mapping[str, Any]], requests: Mapping[str, list[str]], t: Thresholds = THRESHOLDS
) -> list[dict[str, Any]]:
    """The rows as the API shows them, with the approval rate, the trend and the suggestions. Pure."""
    out = []
    for r in raw:
        policies = [str(p) for p in r["policies"]]
        counts = {k: int(r[k]) for k in COUNTS}
        row: dict[str, Any] = {
            "policies": policies,
            "command_shape": str(r["command_shape"] or ""),
            "tool_name": str(r["tool_name"] or ""),
        } | counts
        ids = list(requests.get(_key(policies), []))
        decided = counts["approved"] + counts["rejected"] + counts["abandoned"]
        out.append(
            row
            | {
                "rule": _key(policies) or "(none)",
                "approval_rate": _rate(counts["approved"], decided),
                "trend": _trend(counts["asks"], counts["previous_asks"]),
                "exception_requests": {"open": len(ids), "ids": ids[:20]},
                "suggestions": [s.json() for s in suggest(row, len(ids), t)],
            }
        )
    return out


def report(
    store: TelemetryStore,
    session: Session,
    tenant_id: str,
    scopes: Sequence[Path],
    start: datetime,
    end: datetime,
    harness: str | None,
) -> dict[str, Any]:
    previous = start - (end - start)
    asks = store.asks(tenant_id, scopes, previous, start, end, harness, MAX_ROWS)
    rows = report_rows(asks, open_requests(session, tenant_id, scopes))
    return {
        "previous_from": previous.isoformat(),
        "answer_window_minutes": ANSWER_WINDOW_MINUTES,
        "thresholds": asdict(THRESHOLDS),
        "rows": rows,
    }


CSV_COLUMNS = (
    "rule",
    "command_shape",
    "tool_name",
    "asks",
    "previous_asks",
    "trend",
    "approved",
    "rejected",
    "abandoned",
    "pending",
    "approval_rate",
    "developers",
    "teams",
    "open_exception_requests",
    "suggestions",
)


def to_csv(rows: Sequence[Mapping[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        cells = dict(r) | {
            "open_exception_requests": r["exception_requests"]["open"],
            "suggestions": " ".join(s["kind"] for s in r["suggestions"]),
        }
        writer.writerow(["" if cells[c] is None else cells[c] for c in CSV_COLUMNS])
    return buffer.getvalue()


# --- draft this change -------------------------------------------------------------------------------------


def with_change(bundle: Bundle, node: str, change: Mapping[str, Any], reason: str) -> Bundle:
    """The tree with the change on the node: a policy exception added, or a permission deny rule added (the
    node's other entries and modes kept)."""
    files = {f.path: f.data for f in bundle.files}
    modes = {f.path: f.mode for f in bundle.files}
    try:
        settings = tree_edit.read_tree(files).get(node).data.get("settings") or {}
        current = settings.get(change["setting"]) if isinstance(settings, dict) else None
        current = current if isinstance(current, dict) else {}
        if change["setting"] == POLICY_EXCEPTIONS_KEY:
            entry = {
                "tool": "Bash",
                "command": change["command"],
                "waives": change["waives"],
                "reason": reason,
            }
            op = tree_edit.SetSetting(
                op="set_setting",
                node=node,
                key=POLICY_EXCEPTIONS_KEY,
                mode=current.get("mode"),
                add=[*(current.get("add") or []), entry],
            )
        else:
            deny = [*(current.get("deny") or []), change["deny"]]
            op = tree_edit.SetSetting(
                op="set_setting",
                node=node,
                key=PERMISSIONS_KEY,
                mode=current.get("mode"),
                allow=list(current.get("allow") or []),
                ask=list(current.get("ask") or []),
                deny=list(dict.fromkeys(deny)),
            )
        applied = tree_edit.apply(files, [op])
    except tree_edit.EditError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    return Bundle.of(BundleFile(path, data, modes.get(path, REGULAR)) for path, data in applied.files.items())


def change_for(
    kind: Literal["allow", "deny"],
    policies: Sequence[str],
    command_shape: str,
    tool_name: str,
    command: str | None,
) -> dict[str, Any]:
    """The change a suggestion drafts, derived again on the server from the rule and the shape (400 or 422
    when there is none): never taken from the caller. `command` narrows an allow's exception (checked like the
    setting)."""
    shape = parse_shape(command_shape, tool_name)
    if shape is None:
        raise HTTPException(400, "not a recorded command shape")
    change = allow_change(policies, shape) if kind == "allow" else deny_change(shape)
    if change is None:
        what = "a policy exception" if kind == "allow" else "a permission rule"
        raise HTTPException(422, f"{what} cannot express this ask: change the policy bundle instead")
    if kind == "allow" and command:
        try:
            checked = PolicyException.model_validate({"command": command, "waives": change["waives"]})
        except ValidationError as exc:
            raise HTTPException(400, f"command: {exc.errors()[0]['msg']}") from exc
        change = change | {"command": checked.command}
    return change


def make_draft(
    session: Session,
    principal: Principal,
    *,
    kind: Literal["allow", "deny"],
    policies: Sequence[str],
    command_shape: str,
    tool_name: str,
    node: str,
    command: str | None,
) -> tuple[ConfigDraft, dict[str, Any], dict[str, Any]]:
    """A draft from the live version with the suggestion's change on `node`, and the policy test runner's
    answer on the recorded shape (the draft next to live). Never published. 422 when the config does not take
    the change there (a locked setting), and nothing is created."""
    change = change_for(kind, policies, command_shape, tool_name, command)
    base = live_version(session, principal.tenant_id)
    if base is None:
        raise HTTPException(409, "nothing is published yet")
    reason = f"From the asks report: {command_shape}"[:500]
    tree = with_change(drafts.version_bundle(session, base), node, change, reason)
    model, issues = drafts.validate(principal.tenant_id, tree)
    errors = [i for i in issues if i.level == "error"]
    if model is None or errors:
        message = errors[0].message if errors else "the config does not validate"
        raise HTTPException(422, f"this change cannot be made on {node}: {message}")
    what = change.get("command") or change.get("deny")
    draft = drafts.create(
        session,
        principal.tenant_id,
        principal.actor,
        f"{'Allow' if kind == 'allow' else 'Deny'} {what} on {node}",
        base,
        tree=tree,
        origin={
            "source": "asks_report",
            "kind": kind,
            "command_shape": command_shape,
            "policy_ids": sorted(set(policies)),
        },
        description=f"From the asks report: {command_shape} ({_key(policies) or 'no policy'}).",
    )
    shape = parse_shape(command_shape, tool_name)
    sample = sample_command(shape) if shape else None
    samples = [Sample(name=f"asked: {command_shape}", command=sample)] if sample else []
    tests = drafts.run_policy_tests(
        session,
        principal.tenant_id,
        draft,
        bundle=None,
        node=node,
        samples=samples,
        unit_tests=False,
        saved=False,
        trace=False,
    )
    return draft, change, tests
