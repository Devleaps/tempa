"""Policy decisions for one Tempa event, using the agent-policies engine copied into `policy/`.

All bundles in the caller's profile are evaluated together (that is how agent-policies combines the
segments of a shell command), then each bundle on its own to attribute the outcome. The strictest outcome
wins: deny > ask > guidance > allow > defer. A shell command no rule has an opinion on gets the profile's
`default_decision`; other tools without an opinion are deferred to the harness's own permission system.

Rules apply by tool kind (`tempa_api.tool_kinds`), so the same policy holds for every harness: shell rules
for `shell`, the fetch allowlist for `fetch`, file-edit guidance for `write` and `edit`, the MCP allowlist
for `mcp`.
"""

import logging
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from policy.evaluation.handlers import (
    evaluate_bash_rules,
    evaluate_guidance,
    evaluate_webfetch_rules,
    using_evaluator,
)
from policy.evaluation.parser import BashCommandParser, ParsedCommand, ParseError
from policy.evaluation.rego import RegoEvaluator
from policy.server.enums import SourceClient
from policy.server.mapper_utils import separate_results
from policy.server.models import (
    PatchLine,
    PolicyAction,
    PolicyDecision,
    PolicyGuidance,
    PostFileEditEvent,
    StructuredPatch,
    ToolUseEvent,
)
from tempa_api import policy_exceptions
from tempa_api.schema.decision import Decision
from tempa_api.schema.event import McpTool, TempaEvent
from tempa_api.schema.profile import Profile
from tempa_api.tool_kinds import (
    FILE_EDIT_KINDS,
    MCP_PROXY_NAMES,
    READ_ONLY_KINDS,
    SESSION_TOOLS,
    Classified,
    classify,
    shell_command,
)
from tempa_config.model import BundleDef
from tempa_config.rego import DeniedBuiltins, refuse_denied_builtins

log = logging.getLogger(__name__)

# The agent-policies engine's own tool names for the kinds it has rules for.
ENGINE_TOOL_NAMES = {"shell": "Bash", "fetch": "WebFetch"}
SOURCE_CLIENTS = {"gemini-cli": SourceClient.GEMINI}
# Tools the tempa proxy offers itself (no endpoint): the work item and step (TEMPA-033, TEMPA-034).
MCP_PROXY_OWN_TOOLS = frozenset({"work_item", "work_step"})
MCP_POLICY_ID = "tempa/mcp-allowlist"
DEFAULT_POLICY_ID = "tempa/default-decision"
REFUSED_POLICY_ID = "tempa/refused-bundles"
"""The version's bundles use a builtin a policy may not use (`tempa_config.rego`): none is evaluated."""


class EvaluatorCache:
    """One compiled evaluator per config version, built from that version's bundles. `factory` makes it (a
    draft's test runner uses one without network lookups, TEMPA-087).

    Bundles that use a denied builtin get no evaluator: `get` raises `DeniedBuiltins`, also for a version
    published before the validator refused them (threat model T-POL-6). The refusal is kept like an
    evaluator, so a refused version is compiled once."""

    def __init__(self, size: int = 4, factory: Callable[..., RegoEvaluator] = RegoEvaluator) -> None:
        self.size = size
        self.factory = factory
        self._evaluators: OrderedDict[str, RegoEvaluator | DeniedBuiltins] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, version: str, bundles: dict[str, BundleDef]) -> RegoEvaluator:
        with self._lock:
            if version in self._evaluators:
                self._evaluators.move_to_end(version)
                return _usable(self._evaluators[version])
            with tempfile.TemporaryDirectory(prefix="tempa-policies-") as tmp:
                for bundle in bundles.values():
                    for name, source in bundle.files.items():
                        path = Path(tmp) / bundle.name / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(source)
                evaluator = self.factory(policy_dir=tmp)  # compiled in memory; the files can go
            found: RegoEvaluator | DeniedBuiltins = evaluator
            if evaluator.bundle is not None:  # no bundle: no rule files, nothing to evaluate
                try:
                    refuse_denied_builtins(evaluator.interpreter, evaluator.bundle)
                except DeniedBuiltins as refused:
                    log.warning("the policy bundles of %s are not evaluated: %s", version, refused)
                    found = refused
            self._evaluators[version] = found
            while len(self._evaluators) > self.size:
                self._evaluators.popitem(last=False)
            return _usable(found)


def _usable(found: RegoEvaluator | DeniedBuiltins) -> RegoEvaluator:
    if isinstance(found, DeniedBuiltins):
        raise DeniedBuiltins(found.names)  # a new one per call: a raised exception collects its traceback
    return found


evaluators = EvaluatorCache()


@dataclass
class _Outcome:
    decisions: list[PolicyDecision] = field(default_factory=list)
    guidances: list[PolicyGuidance] = field(default_factory=list)


def _tool_use_event(event: TempaEvent, kind: str, bundles: list[str]) -> ToolUseEvent:
    assert event.tool is not None
    is_bash = kind == "shell"
    return ToolUseEvent(
        session_id=event.session_id,
        source_client=SOURCE_CLIENTS.get(event.harness, SourceClient.CLAUDE_CODE),
        tool_name=ENGINE_TOOL_NAMES.get(kind, event.tool.name),
        tool_is_bash=is_bash,
        tool_is_mcp=kind == "mcp",
        command=shell_command(event.tool.input) if is_bash else None,
        parameters=None if is_bash else {"tool_input": event.tool.input, "cwd": event.cwd},
        workspace_root=event.cwd,
        cwd=event.cwd,
        enabled_bundles=bundles,
    )


def _file_edit_event(event: TempaEvent, bundles: list[str]) -> PostFileEditEvent:
    assert event.tool is not None
    response: dict[str, Any] = event.tool.response or {}
    patches = []
    for raw in response.get("structuredPatch") or []:
        lines = []
        for line in raw.get("lines", []):
            op = {"+": "added", "-": "removed"}.get(line[:1], "unchanged")
            lines.append(PatchLine(operation=op, content=line[1:] if line[:1] in "+- " else line))
        patches.append(
            StructuredPatch(
                oldStart=raw.get("oldStart", 0),
                oldLines=raw.get("oldLines", 0),
                newStart=raw.get("newStart", 0),
                newLines=raw.get("newLines", 0),
                lines=lines,
            )
        )
    return PostFileEditEvent(
        session_id=event.session_id,
        source_client=SOURCE_CLIENTS.get(event.harness, SourceClient.CLAUDE_CODE),
        file_path=event.tool.input.get("file_path"),
        operation=event.tool.name,
        content=response.get("content"),
        structured_patch=patches or None,
        workspace_root=event.cwd,
        enabled_bundles=bundles,
    )


def _run(event: TempaEvent, kind: str, bundles: list[str], evaluator: RegoEvaluator) -> _Outcome:
    results: list[PolicyDecision | PolicyGuidance] = []
    with using_evaluator(evaluator):
        if event.type == "tool.pre" and kind in ENGINE_TOOL_NAMES:
            tool_event = _tool_use_event(event, kind, bundles)
            results += evaluate_bash_rules(tool_event)
            results += evaluate_webfetch_rules(tool_event)
        elif event.type == "tool.post" and kind in FILE_EDIT_KINDS:
            results += evaluate_guidance(_file_edit_event(event, bundles))
    decisions, guidances = separate_results(results)
    return _Outcome(decisions, guidances)


def _mcp_decision(tool_name: str, mcp: McpTool | None, profile: Profile) -> tuple[str, str] | None:
    """MCP tools only through the tempa proxy, and only endpoints and tools on the profile's allowlist.

    With `allow_external_mcp` other servers have no Tempa opinion: the harness's own permissions decide.
    An MCP tool whose name Tempa cannot parse is treated like another server.
    """
    if mcp is None:
        if profile.policies.allow_external_mcp:
            return None
        return "deny", f"'{tool_name}' is an MCP tool Tempa cannot place; MCP runs through Tempa only."
    server = mcp.server
    if server not in MCP_PROXY_NAMES:
        if profile.policies.allow_external_mcp:
            return None
        return (
            "deny",
            f"MCP server '{server}' is not part of your Tempa profile; MCP runs through Tempa only.",
        )
    if mcp.endpoint is None and mcp.tool in MCP_PROXY_OWN_TOOLS:
        return "allow", f"'{mcp.tool}' is Tempa's own tool."
    if mcp.endpoint is None:
        return "deny", f"'{tool_name}' does not name a Tempa MCP endpoint and tool."
    endpoint, tool = mcp.endpoint, mcp.tool
    allowed = {m.name: m for m in profile.mcp}
    if endpoint not in allowed:
        return "deny", f"MCP endpoint '{endpoint}' is not in your profile for this repo."
    tools = allowed[endpoint].tools
    if tools is not None and tool not in tools:
        return "deny", f"Tool '{tool}' of MCP endpoint '{endpoint}' is not on the allowlist."
    return "allow", f"'{endpoint}' is in your Tempa profile."


def decide(
    event: TempaEvent,
    profile: Profile,
    bundles: dict[str, BundleDef],
    *,
    cache: EvaluatorCache = evaluators,
    key: str | None = None,
) -> Decision:
    """The decision for one event. The bundles' evaluator comes from `cache` under `key` (default the
    profile's version, which names a published config version's bundles; a draft passes a key per tree)."""
    version = profile.version
    names = [b.name for b in profile.policies.bundles]

    if event.type not in ("tool.pre", "tool.post") or event.tool is None:
        return Decision(decision="defer", reason=None, policy_ids=[], bundle_version=version)

    tool: Classified = classify(event.tool)
    if event.type == "tool.pre":
        if tool.kind == "mcp":
            mcp = _mcp_decision(event.tool.name, tool.mcp, profile)
            if mcp is not None:
                return Decision(
                    decision=mcp[0], reason=mcp[1], policy_ids=[MCP_POLICY_ID], bundle_version=version
                )
        if tool.kind in READ_ONLY_KINDS or event.tool.name in SESSION_TOOLS:
            return Decision(decision="allow", reason=None, policy_ids=[], bundle_version=version)

    try:
        evaluator = cache.get(key or version, bundles)
    except DeniedBuiltins as refused:
        return _refused(event, tool.kind, version, refused)
    combined = _run(event, tool.kind, names, evaluator)
    kind, reason = _combine(combined)
    guidance = "\n\n".join(g.content for g in combined.guidances) or None

    policy_ids: list[str] = []
    if kind == "defer" and tool.kind == "shell" and event.type == "tool.pre":
        kind = profile.policies.default_decision
        reason = reason or f"No policy covers this command; the default for this profile is {kind}."
        policy_ids = [DEFAULT_POLICY_ID]
    elif kind != "defer" or guidance:
        policy_ids = _attribute(event, tool.kind, names, evaluator, kind)

    if kind == "defer" and guidance and event.type == "tool.post":
        kind = "guidance"
    decision = Decision(
        decision=kind, reason=reason, guidance=guidance, policy_ids=policy_ids, bundle_version=version
    )
    if tool.kind == "shell" and event.type == "tool.pre":
        # The profile's policy exceptions (TEMPA-278): only for a plain shell command, only for the policies
        # they name.
        return policy_exceptions.waive(decision, profile.policies.exceptions, shell_command(event.tool.input))
    return decision


def _refused(event: TempaEvent, kind: str, version: str, refused: DeniedBuiltins) -> Decision:
    """The decision when the version's bundles are not evaluated: what the rules would have judged (a shell
    command, a fetch) is denied, never allowed; anything else is left to the harness, as when no rule has an
    opinion."""
    if event.type != "tool.pre" or kind not in ENGINE_TOOL_NAMES:
        return Decision(decision="defer", reason=None, policy_ids=[], bundle_version=version)
    reason = f"Tempa cannot evaluate this profile's policies: {refused}. Ask your platform owner to fix them."
    return Decision(decision="deny", reason=reason, policy_ids=[REFUSED_POLICY_ID], bundle_version=version)


def _combine(outcome: _Outcome) -> tuple[str, str | None]:
    for action in (PolicyAction.DENY, PolicyAction.ASK):
        match = next((d for d in outcome.decisions if d.action == action), None)
        if match is not None:
            return str(action.value), match.reason
    allow = next((d for d in outcome.decisions if d.action == PolicyAction.ALLOW), None)
    if outcome.guidances:
        return ("guidance" if allow else "defer"), allow.reason if allow else None
    if allow is not None:
        return "allow", allow.reason
    return "defer", None


def _attribute(
    event: TempaEvent, tool_kind: str, bundles: list[str], evaluator: RegoEvaluator, kind: str
) -> list[str]:
    """Which bundles produce the winning outcome on their own (policy ids are bundle names)."""
    ids = []
    for name in bundles:
        alone = _run(event, tool_kind, [name], evaluator)
        if (
            kind in ("deny", "ask", "allow")
            and any(d.action.value == kind for d in alone.decisions)
            or kind in ("guidance", "defer")
            and alone.guidances
        ):
            ids.append(name)
    return ids


# --- explain: how a decision came about (TEMPA-087) ---------------------------------------------------------


def _path(event: TempaEvent, tool: Classified) -> str:
    """Which part of the engine decides the event (the table in docs/policies.md)."""
    assert event.tool is not None
    if event.type == "tool.pre":
        if tool.kind == "mcp":
            return "mcp_allowlist"
        if tool.kind in READ_ONLY_KINDS or event.tool.name in SESSION_TOOLS:
            return "read_only"
        if tool.kind == "shell":
            return "shell_rules"
        if tool.kind == "fetch":
            return "fetch_allowlist"
    elif tool.kind in FILE_EDIT_KINDS:
        return "file_edit_guidance"
    return "none"


def _sequence(commands: list[ParsedCommand]) -> list[ParsedCommand]:
    """The commands the engine evaluates one by one, in its order (`RegoEvaluator._evaluate_sequence`)."""
    out: list[ParsedCommand] = []
    for command in commands:
        out += [*_sequence(command.group)] if command.group is not None else [command]
        for sub in command.pipes + command.process_substitutions:
            out += _sequence([sub, *sub.chained])
    return out


def _decisions_json(decisions: list[PolicyDecision]) -> list[dict[str, Any]]:
    return [{"action": d.action.value, "reason": d.reason} for d in decisions]


def _segments(event: TempaEvent, names: list[str], evaluator: RegoEvaluator) -> list[dict[str, Any]] | None:
    """Per command of a shell line, what each bundle decides for it; None when the line does not parse."""
    tool_event = _tool_use_event(event, "shell", names)
    try:
        parsed = BashCommandParser.parse(tool_event.command or "")
    except ParseError:
        return None
    commands = _sequence([parsed, *parsed.chained])
    rows: list[dict[str, Any]] = [
        {"command": c.get_command_text() or c.executable, "executable": c.executable, "decisions": []}
        for c in commands
    ]
    for name in names:
        per_segment = evaluator.evaluate_segments(tool_event, parsed, [name])
        if len(per_segment) != len(rows):
            return None  # the engine walked the line differently: no per-command view
        for row, decisions in zip(rows, per_segment, strict=True):
            row["decisions"] += [{"bundle": name} | d for d in _decisions_json(decisions)]
    return rows


def trace(
    event: TempaEvent,
    profile: Profile,
    bundles: dict[str, BundleDef],
    *,
    cache: EvaluatorCache = evaluators,
    key: str | None = None,
) -> dict[str, Any]:
    """How `decide` reaches its decision for the event: the tool's kind, which part of the engine decides
    it, what each of the profile's bundles says on its own, and for a shell line each command's decisions per
    bundle. Read-only; the decision itself is `decide`'s."""
    names = [b.name for b in profile.policies.bundles]
    if event.tool is None:
        return {"kind": None, "path": "none", "bundles": [], "segments": None}
    tool = classify(event.tool)
    path = _path(event, tool)
    out: dict[str, Any] = {
        "kind": tool.kind,
        "mcp": tool.mcp.model_dump() if tool.mcp is not None else None,
        "path": path,
        "default_decision": profile.policies.default_decision,
        "bundles": [],
        "segments": None,
    }
    if path in ("mcp_allowlist", "read_only", "none"):
        return out
    try:
        evaluator = cache.get(key or profile.version, bundles)
    except DeniedBuiltins as refused:
        return out | {"error": str(refused)}
    for name in names:
        alone = _run(event, tool.kind, [name], evaluator)
        out["bundles"].append(
            {
                "name": name,
                "decisions": _decisions_json(alone.decisions),
                "guidances": [g.content for g in alone.guidances],
            }
        )
    if path == "shell_rules":
        out["segments"] = _segments(event, names, evaluator)
    return out
