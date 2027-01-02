"""The settings catalogue (TEMPA-085): a machine-readable description of every setting the validator knows.

One source for the forms in tempa-web, the MCP tools and the resolver's defaults: per setting its shape
(`list` of asset names, an `object` of rule lists, or a single `value`), the modes it may have, the schema of
its value, its default when no level sets it, a docs link, and what a lower level may do given the mode the
level above chose. `tests/test_settings_catalogue.py` fails when the validator learns a setting this file does
not describe.
"""

from typing import Any, Literal, get_args

from pydantic import BaseModel

from tempa_config.model import (
    ACCOUNT_KINDS,
    COLLECTION_KEYS,
    DURATION,
    EXCEPTION_COMMAND_MAX,
    FAIL_MODES,
    ITEM_NAME,
    ON_VIOLATION,
    PERMISSIONS_KEY,
    POLICY_EXCEPTIONS_KEY,
    SCALAR_KEYS,
    TRAIL_CHECK_MODES,
    WAIVABLE_POLICY,
    WORK_TRACKER,
    Mode,
    NodeKind,
    Role,
)

Shape = Literal["list", "object", "entries", "value"]
Widget = Literal["assets", "rules", "duration", "select", "toggle", "json"]

DOCS = "docs/config.md#settings-and-modes"

MODES: dict[str, str] = {
    "locked": "Lower levels may not change or remove it.",
    "extendable": "Lower levels may add to it, not remove from it.",
    "open": "Lower levels may add, remove or override.",
}
"""What each mode means for the levels below the one that sets it."""

ITEM_SCHEMA: dict[str, Any] = {"type": "string", "pattern": ITEM_NAME}
"""An item of a list setting: an asset name, or a policy bundle (a Rego package, so underscores too)."""
RULE_SCHEMA: dict[str, Any] = {"type": "array", "items": {"type": "string", "minLength": 1}}
BOOLEAN: dict[str, Any] = {"type": "boolean"}
POLICY_EXCEPTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["command", "waives"],
    "additionalProperties": False,
    "properties": {
        "tool": {"enum": ["Bash"]},
        "command": {"type": "string", "minLength": 1, "maxLength": EXCEPTION_COMMAND_MAX},
        "waives": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string", "pattern": WAIVABLE_POLICY},
        },
        "reason": {"type": ["string", "null"], "maxLength": 500},
        "request": {"type": ["string", "null"], "maxLength": 64},
    },
}
"""One policy exception (`entries`): the command's metacharacter rule is the validator's."""


class SettingSpec(BaseModel):
    """One setting as the catalogue describes it."""

    key: str
    label: str
    shape: Shape
    description: str
    modes: list[Mode]
    """The modes a level may give it."""
    default_mode: Mode
    """The mode a level gets when it does not say (the validator's default for the shape)."""
    widget: Widget
    """How a form edits it."""
    item_kind: str | None = None
    """`list`: the kind of asset its items name (standard, skill, command, agent, mcp, bundle)."""
    fields: list[str] = []
    """`list`: add and remove; `object`: its rule lists; `value`: value."""
    value_schema: dict[str, Any]
    """JSON Schema: of one item (`list`), of each rule list (`object`), of the value (`value`)."""
    default: Any
    """What applies when no level sets it."""
    inheritance: dict[str, str]
    """Per mode of the level above: what a lower level may still do."""
    docs: str = DOCS


def _list(key: str, label: str, description: str) -> SettingSpec:
    item = COLLECTION_KEYS[key]
    plural = {"bundle": "bundles", "mcp": "endpoints"}.get(item, f"{item}s")
    if key == "policies":
        locked = "only add bundles (guardrails only tighten, strictest wins); never remove one"
    else:
        locked = f"nothing: the {plural} above are fixed and no more can be added"
    return SettingSpec(
        key=key,
        label=label,
        shape="list",
        description=description,
        modes=["locked", "extendable", "open"],
        default_mode="extendable",
        widget="assets",
        item_kind=item,
        fields=["add", "remove"],
        value_schema=ITEM_SCHEMA,
        default=[],
        inheritance={
            "locked": locked,
            "extendable": f"add {plural}; not remove the ones added above",
            "open": f"add {plural}, and remove the ones a level above added with open",
        },
    )


def _value(
    key: str,
    label: str,
    description: str,
    schema: dict[str, Any],
    default: Any,
    widget: Widget,
    docs: str = DOCS,
) -> SettingSpec:
    return SettingSpec(
        key=key,
        label=label,
        shape="value",
        description=description,
        modes=["locked", "open"],
        default_mode="open",
        widget=widget,
        fields=["value"],
        value_schema=schema,
        default=default,
        inheritance={"locked": "not change it", "open": "set another value, which applies from there down"},
        docs=docs,
    )


WORK_REFERENCES_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["tracker", "pattern"],
        "additionalProperties": False,
        "properties": {
            "tracker": {"type": "string", "pattern": WORK_TRACKER.pattern},
            "pattern": {"type": "string", "minLength": 1},
            "url": {"type": "string", "pattern": r"^https://.*\{key\}"},
        },
    },
}
WORK_BOARD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "visibility": {"enum": ["team", "named"]},
        "approved_ref": {"type": "string"},
    },
    "if": {"properties": {"visibility": {"const": "named"}}, "required": ["visibility"]},
    "then": {
        "required": ["approved_ref"],
        "properties": {"approved_ref": {"minLength": 1, "pattern": r"\S"}},
    },
}

ACCOUNT_POLICY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "allowed_kinds": {
            "type": "array",
            "items": {"enum": list(ACCOUNT_KINDS)},
            "uniqueItems": True,
        },
        "on_violation": {"enum": list(ON_VIOLATION)},
        "require_training_attestation": {"type": "boolean"},
    },
}

_SPECS: list[SettingSpec] = [
    _list("standards", "Standards", "Coding standards, rendered as rules for the harness."),
    _list("skills", "Skills", "Agent Skills the harness may use."),
    _list("commands", "Commands", "Harness commands (slash commands)."),
    _list("agents", "Subagents", "Subagents the harness may start."),
    _list("mcp", "MCP endpoints", "MCP endpoints reached through Tempa's proxy."),
    _list("policies", "Policy bundles", "Rego policy bundles that decide on every tool call."),
    SettingSpec(
        key=PERMISSIONS_KEY,
        label="Permissions",
        shape="object",
        description=(
            "The harness's own permission rules, for example Bash(git push:*); they combine strictest-wins."
        ),
        modes=["locked", "extendable", "open"],
        default_mode="extendable",
        widget="rules",
        fields=["allow", "ask", "deny"],
        value_schema=RULE_SCHEMA,
        default={"allow": [], "ask": [], "deny": []},
        inheritance={
            "locked": "only add ask and deny rules (they only tighten); never allow rules",
            "extendable": "add allow, ask and deny rules; the rules above stay",
            "open": "add allow, ask and deny rules; the rules above stay",
        },
    ),
    SettingSpec(
        key=POLICY_EXCEPTIONS_KEY,
        label="Policy exceptions",
        shape="entries",
        description=(
            "Shell commands that the named policies no longer deny or ask about, for example "
            "{tool: Bash, command: 'terraform plan:*', waives: [tf_guardrails]}. A call another policy "
            "decides stays decided."
        ),
        modes=["locked", "extendable", "open"],
        default_mode="extendable",
        widget="json",
        fields=["add"],
        value_schema=POLICY_EXCEPTION_SCHEMA,
        default=[],
        inheritance={
            "locked": "nothing: no exception can be added below (lock it empty to allow none)",
            "extendable": "add exceptions; the ones above stay",
            "open": "add exceptions; the ones above stay",
        },
        docs="docs/config.md#policy_exceptions-exceptions-to-the-policies",
    ),
    _value(
        "sync_interval",
        "Sync interval",
        "How often the CLI fetches its profile, for example 15m.",
        {"type": "string", "pattern": DURATION.pattern},
        "15m",
        "duration",
    ),
    _value(
        "default_decision",
        "Default decision",
        "The decision when no policy matches a shell command.",
        {"enum": ["allow", "ask", "deny"]},
        "allow",
        "select",
    ),
    _value(
        "fail_mode",
        "Fail mode",
        "What the CLI does with a tool call it cannot get a decision for (the control plane unreachable "
        "without a usable cache, no answer in time, an error): ask asks the developer, closed denies it with "
        "a reason that says how to proceed. Read-only tools stay allowed. Closed holds on Claude Code and "
        "Antigravity; Codex and the Gemini CLI still run the call when the hook process itself does not "
        "answer, and GitHub Copilot does on a timeout.",
        {"enum": list(FAIL_MODES)},
        "ask",
        "select",
        "docs/config.md#fail_mode-when-tempa-cannot-decide",
    ),
    _value(
        "allow_external_mcp",
        "Allow other MCP servers",
        "Whether MCP servers other than Tempa's proxy reach the harness (under its own permissions).",
        BOOLEAN,
        True,
        "toggle",
    ),
    _value(
        "local_evaluation",
        "Local policy evaluation",
        "Whether the CLI decides shell commands on the laptop from the compiled policies (TEMPA-123b); "
        "off sends every one to the control plane.",
        BOOLEAN,
        True,
        "toggle",
    ),
    _value(
        "telemetry", "Telemetry", "Whether the harness sends telemetry to Tempa.", BOOLEAN, True, "toggle"
    ),
    _value("log_prompts", "Log prompts", "Whether telemetry includes prompt text.", BOOLEAN, False, "toggle"),
    _value(
        "log_tool_details",
        "Log tool details",
        "Whether telemetry includes tool inputs (commands, file paths).",
        BOOLEAN,
        False,
        "toggle",
    ),
    _value(
        "decision_trail",
        "Decision trail",
        "Whether the CLI keeps the agent's complete history (prompts, answers, tool calls with their full "
        "output, Tempa's decisions) of every session, with or without a pull request, with secrets redacted, "
        "as evidence "
        "that only auditors and platform owners read. The developer's profile shows it. Enterprise plan; "
        "on other plans it stays off.",
        BOOLEAN,
        False,
        "toggle",
        "docs/config.md#decision_trail-the-agents-history-per-pull-request",
    ),
    _value(
        "decision_trail_check",
        "Decision trail check",
        "What the check on a pull request says when a commit has neither a decision trail nor a declaration: "
        "block fails it, warn passes and names the commit, off means no check. Applies where the decision "
        "trail is on and the repo's Git host is connected.",
        {"enum": list(TRAIL_CHECK_MODES)},
        "warn",
        "select",
        "docs/config.md#decision_trail_check-every-commit-of-a-pull-request-accounted-for",
    ),
    _value(
        "work_references",
        "Work references",
        "How the CLI recognises an issue or story in a prompt or branch name: a list of "
        "{tracker, pattern, url}.",
        WORK_REFERENCES_SCHEMA,
        [],
        "json",
    ),
    _value(
        "work_board",
        "Work board",
        "Whether the work board shows people by name (named needs approved_ref: the DPIA or decision).",
        WORK_BOARD_SCHEMA,
        {"visibility": "team"},
        "json",
        "docs/config.md#work_board-names-on-the-work-board",
    ),
    _value(
        "account_policy",
        "Claude account policy",
        "Which kinds of Claude account a session may use (api_key, cloud, team_or_enterprise, personal, "
        "unknown), what happens otherwise (inform, ask once, block tool calls), and whether a possibly "
        "personal account must attest that model training is off.",
        ACCOUNT_POLICY_SCHEMA,
        {
            "allowed_kinds": list(ACCOUNT_KINDS),
            "on_violation": "inform",
            "require_training_attestation": False,
        },
        "json",
        "docs/config.md#account_policy-which-claude-accounts",
    ),
]

CATALOGUE: dict[str, SettingSpec] = {spec.key: spec for spec in _SPECS}
"""Every setting, in the order forms show them and node.yaml lists them."""

SCALAR_DEFAULTS: dict[str, Any] = {key: CATALOGUE[key].default for key in SCALAR_KEYS}
"""The value of each single-value setting when no level sets it (the resolver's defaults)."""


def catalogue_json() -> dict[str, Any]:
    """The catalogue as the API serves it."""
    return {
        "modes": MODES,
        "kinds": list(get_args(NodeKind)),
        "roles": list(get_args(Role)),
        "settings": [spec.model_dump(mode="json") for spec in _SPECS],
    }
