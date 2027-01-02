"""The config repo's file formats and the loaded in-memory model.

`ConfigModel` is what the loader produces and what tempa-api stores as a config version snapshot; the
profile resolver works from it without going back to git.
"""

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tempa_config.repos import REPO

Mode = Literal["locked", "extendable", "open"]
NodeKind = Literal["tenant", "opco", "dept", "team", "project"]
Role = Literal["platform_owner", "node_admin", "team_lead", "standards_owner", "auditor", "developer"]
DecisionKind = Literal["allow", "deny", "ask"]

KIND_RANK: dict[str, int] = {"tenant": 0, "opco": 1, "dept": 2, "team": 3, "project": 4}

NAME = r"^[a-z0-9][a-z0-9-]*$"
NODE_ID = r"^[a-z0-9][a-z0-9-]*$"
DURATION = re.compile(r"^(\d+)([smhd])$")
DURATION_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}

# Items in a settings list: asset names, or policy bundle names, which are Rego packages (underscores).
ITEM_NAME = r"^[a-z0-9][a-z0-9_-]*$"
ItemName = Annotated[str, Field(pattern=ITEM_NAME)]
Name = Annotated[str, Field(pattern=NAME)]

# Settings keys and their shape. Collections are lists of asset names; scalars are single values.
COLLECTION_KEYS: dict[str, str] = {
    "standards": "standard",
    "skills": "skill",
    "commands": "command",
    "agents": "agent",
    "mcp": "mcp",
    "policies": "bundle",
}
SCALAR_KEYS = (
    "sync_interval",
    "default_decision",
    "fail_mode",
    "allow_external_mcp",
    "telemetry",
    "log_prompts",
    "log_tool_details",
    "work_references",
    "work_board",
    "account_policy",
    "local_evaluation",
    "decision_trail",
    "decision_trail_check",
)
PERMISSIONS_KEY = "permissions"
POLICY_EXCEPTIONS_KEY = "policy_exceptions"

EXCEPTION_TOOLS = ("Bash",)
"""The tools a policy exception may name: shell commands only, for now."""
EXCEPTION_COMMAND_MAX = 200
SHELL_METACHARACTERS = frozenset(";&|<>$`()\\\n\r'\"{}*?[]!#~")
"""Characters a policy exception's command and the command it waives may not contain: no chains, pipes,
redirects, substitutions, quoting, globs or comments, so an exception covers exactly one plain command."""
WAIVABLE_POLICY = r"^(tempa/default-decision|[a-z0-9][a-z0-9_-]*)$"
"""What `waives` may name: a policy bundle, or the profile's default decision. Never Tempa's MCP allowlist,
account policy, own-files rule or the offline and no-profile rules."""

ACCOUNT_KINDS = ("api_key", "cloud", "team_or_enterprise", "personal", "unknown")
"""The kinds of Claude account the CLI tells apart (TEMPA-132, docs/accounts.md)."""
ON_VIOLATION = ("inform", "ask", "block")
TRAIL_CHECK_MODES = ("block", "warn", "off")
"""`decision_trail_check`: what a pull request with a commit without a trail or a declaration gets."""
FAIL_MODES = ("ask", "closed")
"""`fail_mode` (TEMPA-294): what the CLI does with a tool call it cannot get a decision for."""


def parse_duration(value: str) -> int:
    match = DURATION.match(value)
    if not match:
        raise ValueError(f"'{value[:40]}' is not a duration like 30s, 15m, 1h or 7d")
    return int(match.group(1)) * DURATION_SECONDS[match.group(2)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- settings -----------------------------------------------------------------------------------------


class CollectionSetting(_Strict):
    mode: Mode = "extendable"
    add: list[ItemName] = []
    remove: list[ItemName] = []


class PermissionsSetting(_Strict):
    mode: Mode = "extendable"
    allow: list[str] = []
    ask: list[str] = []
    deny: list[str] = []


class ScalarSetting(_Strict):
    mode: Mode = "open"
    value: Any


def check_exception_command(command: str) -> str:
    """An exception's command: an exact command line or `<prefix>:*`, one plain command without shell
    metacharacters. Returns it with its whitespace collapsed; ValueError otherwise."""
    if not isinstance(command, str):
        raise ValueError("command must be a string")
    body = command.strip()
    prefix = body.endswith(":*")
    if prefix:
        body = body[:-2]
    words = body.split()
    if not words:
        raise ValueError("command must name a command, for example 'terraform plan' or 'terraform plan:*'")
    if len(command) > EXCEPTION_COMMAND_MAX:
        raise ValueError(f"command is longer than {EXCEPTION_COMMAND_MAX} characters")
    bad = sorted({c for c in body if c in SHELL_METACHARACTERS})
    if bad:
        shown = " ".join(repr(c) for c in bad)
        raise ValueError(f"command may not contain shell metacharacters ({shown}): one plain command only")
    return " ".join(words) + (":*" if prefix else "")


class PolicyException(_Strict):
    """One exception to the policies (TEMPA-278): a shell command the named policies no longer deny or ask
    about. Only when every policy that decided the call is in `waives` does the call become allow."""

    tool: Literal["Bash"] = "Bash"
    command: str
    waives: Annotated[list[Annotated[str, Field(pattern=WAIVABLE_POLICY)]], Field(min_length=1)]
    reason: Annotated[str, Field(max_length=500)] | None = None
    request: Annotated[str, Field(max_length=64)] | None = None
    """The exception request it came from, for traceability."""

    @field_validator("command")
    @classmethod
    def _command(cls, value: str) -> str:
        return check_exception_command(value)

    @field_validator("waives")
    @classmethod
    def _waives(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class PolicyExceptionsSetting(_Strict):
    """`policy_exceptions`: exceptions added at each level, kept below; a locked level ends the list (a
    tenant that locks it empty allows none anywhere)."""

    mode: Mode = "extendable"
    add: list[PolicyException] = []


Setting = CollectionSetting | PermissionsSetting | PolicyExceptionsSetting | ScalarSetting


def parse_settings(raw: Any) -> dict[str, Setting]:
    """Validate a `settings:` block. Raises ValueError with the offending key in the message."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("settings must be a mapping")
    out: dict[str, Setting] = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            raise ValueError(f"settings.{key} must be a mapping with a mode")
        if key in COLLECTION_KEYS:
            data = dict(value)
            if key == "policies" and "bundles" in data:
                # node.yaml examples use `bundles:` for policies; it means the same as `add:`.
                data["add"] = [*data.pop("add", []), *data.pop("bundles")]
            out[key] = CollectionSetting.model_validate(data)
        elif key == PERMISSIONS_KEY:
            out[key] = PermissionsSetting.model_validate(value)
        elif key == POLICY_EXCEPTIONS_KEY:
            out[key] = PolicyExceptionsSetting.model_validate(value)
        elif key in SCALAR_KEYS:
            scalar = ScalarSetting.model_validate(value)
            if key == "decision_trail_check" and scalar.value is False:
                scalar.value = "off"  # YAML reads an unquoted `off` as false
            _check_scalar(key, scalar.value)
            out[key] = scalar
        else:
            known = ", ".join([*COLLECTION_KEYS, PERMISSIONS_KEY, POLICY_EXCEPTIONS_KEY, *SCALAR_KEYS])
            raise ValueError(f"unknown setting '{key}' (known: {known})")
    return out


def _check_scalar(key: str, value: Any) -> None:
    if key == "sync_interval":
        if not isinstance(value, str):
            raise ValueError("sync_interval must be a duration like 30s, 15m, 1h or 7d")
        parse_duration(value)
    elif key == "default_decision" and value not in ("allow", "deny", "ask"):
        raise ValueError("default_decision must be allow, deny or ask")
    elif key == "fail_mode" and value not in FAIL_MODES:
        raise ValueError("fail_mode must be ask or closed")
    elif key == "decision_trail_check" and value not in TRAIL_CHECK_MODES:
        raise ValueError("decision_trail_check must be block, warn or off")
    elif key in (
        "allow_external_mcp",
        "telemetry",
        "log_prompts",
        "log_tool_details",
        "local_evaluation",
        "decision_trail",
    ) and not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    elif key == "work_references":
        check_work_references(value)
    elif key == "work_board":
        check_work_board(value)
    elif key == "account_policy":
        check_account_policy(value)


def check_account_policy(value: Any) -> None:
    """`account_policy` (TEMPA-132): which Claude account kinds a session may use, what happens otherwise
    (`inform`, `ask` once, `block` tool calls), and whether a possibly personal account needs a training
    attestation. Every key is optional; a missing one takes the default (all kinds, inform, no attestation).
    """
    keys = {"allowed_kinds", "on_violation", "require_training_attestation"}
    if not isinstance(value, dict) or set(value) - keys:
        raise ValueError("account_policy must be {allowed_kinds, on_violation, require_training_attestation}")
    kinds = value.get("allowed_kinds", list(ACCOUNT_KINDS))
    if not isinstance(kinds, list) or any(k not in ACCOUNT_KINDS for k in kinds):
        raise ValueError(f"account_policy.allowed_kinds must be a list of {', '.join(ACCOUNT_KINDS)}")
    if len(set(kinds)) != len(kinds):
        raise ValueError("account_policy.allowed_kinds lists a kind twice")
    if value.get("on_violation", "inform") not in ON_VIOLATION:
        raise ValueError("account_policy.on_violation must be inform, ask or block")
    if not isinstance(value.get("require_training_attestation", False), bool):
        raise ValueError("account_policy.require_training_attestation must be true or false")


def check_work_board(value: Any) -> None:
    """`work_board`: `{visibility: team | named, approved_ref}` (TEMPA-035).

    `named` shows people by name on the work board: employee monitoring, so it needs a reference to the
    decision that allowed it (a DPIA, the works council's consent).
    """
    if not isinstance(value, dict) or set(value) - {"visibility", "approved_ref"}:
        raise ValueError("work_board must be {visibility: team | named, approved_ref}")
    visibility = value.get("visibility", "team")
    if visibility not in ("team", "named"):
        raise ValueError("work_board.visibility must be team or named")
    ref = value.get("approved_ref")
    if visibility == "named" and not (isinstance(ref, str) and ref.strip()):
        raise ValueError(
            "work_board.visibility named needs approved_ref: a link to the DPIA or decision that allows it"
        )


WORK_TRACKER = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
# The CLI runs these patterns in JavaScript: refuse Python-only syntax instead of letting it fail there.
PYTHON_ONLY_REGEX = (
    "(?P",
    "(?#",
    "(?i",
    "(?m",
    "(?s",
    "(?x",
    "(?a",
    "(?L",
    "(?u",
    r"\A",
    r"\Z",
    "*+",
    "++",
    "?+",
)


def check_work_references(value: Any) -> None:
    """`work_references`: how the CLI recognises an issue or story in a prompt or branch name.

    A list of `{tracker, pattern, url}`: `pattern` is a regex with at most one group (the key; the whole
    match when there is none), `url` an optional https template with `{key}`.
    """
    if not isinstance(value, list):
        raise ValueError("work_references must be a list of {tracker, pattern, url}")
    for i, ref in enumerate(value):
        where = f"work_references[{i}]"
        if (
            not isinstance(ref, dict)
            or not {"tracker", "pattern"} <= set(ref)
            or set(ref) - {"tracker", "pattern", "url"}
        ):
            raise ValueError(f"{where} needs tracker and pattern, and optionally url, nothing else")
        tracker, pattern, url = ref["tracker"], ref["pattern"], ref.get("url")
        if not isinstance(tracker, str) or not WORK_TRACKER.match(tracker):
            raise ValueError(f"{where}.tracker must be a short lowercase name such as github or jira")
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{where}.pattern must be a regular expression")
        if any(token in pattern for token in PYTHON_ONLY_REGEX):
            raise ValueError(f"{where}.pattern uses syntax JavaScript does not support")
        try:
            groups = re.compile(pattern).groups
        except re.error as exc:
            raise ValueError(f"{where}.pattern is not a valid regular expression: {exc}") from exc
        if groups > 1:
            raise ValueError(f"{where}.pattern may have one group (the key), it has {groups}")
        if url is not None and (
            not isinstance(url, str) or not url.startswith("https://") or "{key}" not in url
        ):
            raise ValueError(f"{where}.url must be an https URL with {{key}} in it")


# --- files ----------------------------------------------------------------------------------------------


class GroupBinding(_Strict):
    """An Entra group whose members get a role on this node (and its subtree)."""

    id: str = Field(min_length=1, description="Entra group object id")
    role: Role = "developer"
    default: bool = False
    """Members get this node as their default team."""


class TenantFile(_Strict):
    id: str = Field(pattern=NODE_ID)
    name: str
    default_node: str | None = None
    profile_ttl: str = "7d"
    retention_days: dict[str, int] = {}
    """Telemetry retention in days, `{events, aggregates}`; a key left out takes the installation default."""
    groups: list[GroupBinding] = []
    settings: dict[str, Any] = {}

    @field_validator("profile_ttl")
    @classmethod
    def _ttl(cls, value: str) -> str:
        parse_duration(value)
        return value


class NodeFile(_Strict):
    kind: Literal["opco", "dept", "team", "project"]
    id: str = Field(pattern=NODE_ID)
    name: str | None = None
    repos: list[Annotated[str, Field(pattern=REPO)]] = []
    groups: list[GroupBinding] = []
    settings: dict[str, Any] = {}


McpAuth = Literal["tempa-device", "per-user", "none"]
"""How the proxy reaches an MCP endpoint: `tempa-device` with the tenant's shared upstream credential (if
any), `per-user` with the person's own OAuth sign-in to the server, brokered by tempa-api (TEMPA-283), or
`none` without credentials."""
OAUTH_SCOPE = r"^[\x21\x23-\x5B\x5D-\x7E]+( [\x21\x23-\x5B\x5D-\x7E]+)*$"
"""An OAuth scope: tokens of printable characters without `"` or `\\`, one space apart (RFC 6749 3.3)."""


class McpFile(_Strict):
    name: Name
    description: str | None = None
    url: str = Field(pattern=r"^https?://")
    auth: McpAuth = "tempa-device"
    scope: Annotated[str, Field(pattern=OAUTH_SCOPE, max_length=500)] | None = None
    """For `auth: per-user`: the OAuth scope tempa-api asks for (default `read`)."""
    tools: list[str] | None = None

    @model_validator(mode="after")
    def _per_user(self) -> "McpFile":
        if self.auth == "per-user" and not self.url.startswith("https://"):
            raise ValueError("auth: per-user needs an https url (the server's OAuth metadata is found there)")
        if self.scope is not None and self.auth != "per-user":
            raise ValueError("scope is only for auth: per-user")
        return self


# --- library packs (TEMPA-117) and subscribed packs (TEMPA-118) ------------------------------------------

SEMVER = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$"
"""Semantic versioning without build metadata (`1.2.0`, `2.0.0-rc.1`)."""
PACK_ID = r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$"
PLACEHOLDER = re.compile(r"\{\{\s*([^{}\s]*)\s*\}\}")
PLACEHOLDER_NAME = r"^[a-z][a-z0-9_]{0,63}$"
PLACEHOLDER_VALUE = re.compile(r"^[A-Za-z0-9._~:-]{1,253}$")
"""What a subscriber may fill into an MCP template's URL: a host name, port or path segment, nothing that
could add a path, a query or credentials."""
PRIVATE_HOSTS = re.compile(r"(^|\.)(localhost|local|internal|localdomain|lan|home\.arpa|svc|cluster\.local)$")
BLOB = r"^sha256:[0-9a-f]{64}$"
PACKS_DIR = "packs"
"""Where a tenant's config holds the library packs it subscribed to: `packs/<pack id>/`, written by Tempa."""
PACK_LOCK = "pack.lock"
PACK_KINDS = ("standards", "skills", "commands", "agents", "policies", "mcp")
"""A pack's asset kinds, by their settings key."""

Semver = Annotated[str, Field(pattern=SEMVER, max_length=64)]


class Placeholder(_Strict):
    description: Annotated[str, Field(min_length=1, max_length=500)]
    example: str | None = None


class McpCredential(_Strict):
    description: Annotated[str, Field(min_length=1, max_length=500)]
    """What to store: the subscriber keeps it as the tenant secret `mcp_credential:<name>`."""


class McpTemplateFile(_Strict):
    """`mcp/<name>.yaml` in a pack: an MCP endpoint whose URL has `{{placeholders}}` the subscriber fills."""

    name: Name
    description: str | None = None
    url: Annotated[str, Field(pattern=r"^https://")]
    auth: Literal["tempa-device", "none"] = "none"
    tools: list[str] | None = None
    placeholders: dict[str, Placeholder] = {}
    credential: McpCredential | None = None

    @field_validator("placeholders")
    @classmethod
    def _names(cls, value: dict[str, Placeholder]) -> dict[str, Placeholder]:
        for key in value:
            if not re.match(PLACEHOLDER_NAME, key):
                raise ValueError(f"placeholder '{key}' must be lowercase letters, digits and underscores")
        return value


class McpTemplate(BaseModel):
    name: str
    description: str | None
    url: str
    auth: Literal["tempa-device", "none"]
    tools: list[str] | None
    placeholders: dict[str, Placeholder]
    credential: McpCredential | None
    source: str
    content_hash: str = ""


def fill_template(url: str, values: dict[str, str]) -> str:
    """An MCP template's URL with its placeholders filled in (each must have a value)."""
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], url)


def public_host(url: str) -> str | None:
    """Why an https URL's host is not one Tempa should hand out (credentials, a private name), or None."""
    authority = url.removeprefix("https://").split("/")[0]
    host = authority.split(":")[0].lower()
    if "@" in authority:
        return "no credentials in the URL"
    if not PLACEHOLDER.search(host) and ("." not in host or PRIVATE_HOSTS.search(host)):
        return f"{host} is not a public host"
    return None


class PackLockFile(_Strict):
    """`packs/<pack id>/pack.lock`: what Tempa materialised when the tenant subscribed to a library pack, or
    updated it (TEMPA-118). The files under the folder must be exactly these: they change only through a pack
    update, never by hand."""

    pack: Annotated[str, Field(pattern=PACK_ID)]
    version: Semver
    publisher: Annotated[str, Field(min_length=1, max_length=64)]
    bundle: Annotated[str, Field(pattern=BLOB)]
    """The pack version's bundle id in the library (TEMPA-117): the same content addressing as a config
    bundle."""
    node: Annotated[str, Field(pattern=NODE_ID)] | None = None
    """The node whose settings the subscription adds the pack's assets to."""
    files: dict[str, Annotated[str, Field(pattern=BLOB)]]
    """Every file of the pack version (relative to its folder) with its sha256."""
    mcp_values: dict[str, dict[str, str]] = {}
    """Per MCP template, the values of its placeholders the subscriber gave."""

    @field_validator("mcp_values")
    @classmethod
    def _values(cls, value: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        for template, values in value.items():
            for key, item in values.items():
                if not PLACEHOLDER_VALUE.match(item):
                    raise ValueError(
                        f"{template}.{key}: a placeholder value is letters, digits and . _ ~ : - only"
                    )
        return value


StepId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]


class SubStepDef(_Strict):
    id: StepId
    label: str | None = None


class StepDef(_Strict):
    id: StepId
    label: str | None = None
    sub_steps: list[SubStepDef] = []

    @field_validator("sub_steps", mode="before")
    @classmethod
    def _short_form(cls, value: Any) -> Any:
        # `sub_steps: [build, test]` is short for `[{id: build}, {id: test}]`.
        return [{"id": v} if isinstance(v, str) else v for v in value] if isinstance(value, list) else value


class StepRule(_Strict):
    """Infer a (sub-)step from what the agent does: a tool name and a regex on its command or file path."""

    step: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)?$")]
    tool: str
    """Regex on the tool name, matched as a whole (Bash, Edit|Write|MultiEdit)."""
    command: str | None = None
    """Regex searched in a Bash command."""
    path: str | None = None
    """Regex searched in the edited file's path, relative to the repo."""


class StepsFile(_Strict):
    """`steps.yaml`: the SDLC step model of the tenant (TEMPA-034)."""

    steps: list[StepDef]
    rules: list[StepRule] = []

    @model_validator(mode="after")
    def _consistent(self) -> "StepsFile":
        ids = [s.id for s in self.steps]
        if not ids:
            raise ValueError("steps must not be empty")
        if len(set(ids)) != len(ids):
            raise ValueError("step ids must be unique")
        known = {s.id: {sub.id for sub in s.sub_steps} for s in self.steps}
        for step in self.steps:
            subs = [sub.id for sub in step.sub_steps]
            if len(set(subs)) != len(subs):
                raise ValueError(f"sub-step ids of '{step.id}' must be unique")
        for i, rule in enumerate(self.rules):
            step_id, _, sub = rule.step.partition(".")
            if step_id not in known or (sub and sub not in known[step_id]):
                raise ValueError(f"rules[{i}].step '{rule.step}' is not a step or sub-step in steps")
            for name in ("tool", "command", "path"):
                pattern = getattr(rule, name)
                if pattern is None:
                    continue
                if any(token in pattern for token in PYTHON_ONLY_REGEX):
                    raise ValueError(f"rules[{i}].{name} uses syntax JavaScript does not support")
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise ValueError(f"rules[{i}].{name} is not a valid regular expression: {exc}") from exc
        return self


# Without a steps.yaml: the standard SDLC with the sub-steps of development we push through standards and
# skills, and rules for the tools that give a step away.
TEST_RUNNERS = (
    r"\b(pytest|vitest|jest|mocha|playwright|cypress|go test|cargo test|make test"
    r"|(npm|pnpm|yarn|bun)\b[^|;&]*\btest)\b"
)
SECURITY_TOOLS = r"\b(semgrep|bandit|trivy|gitleaks|npm audit|pnpm audit|pip-audit|osv-scanner|snyk|safety)\b"
TEST_FILES = r"(^|/)(tests?|__tests__|spec)/|\.(test|spec)\.[jt]sx?$|_test\.(py|go)$"
EDITS = "Edit|Write|MultiEdit"
DEFAULT_STEPS = StepsFile.model_validate(
    {
        "steps": [
            {"id": "refine", "label": "Refine", "sub_steps": ["understand", "plan"]},
            {"id": "design", "label": "Design", "sub_steps": ["design"]},
            {"id": "develop", "label": "Develop", "sub_steps": ["build", "test", "security", "docs"]},
            {
                "id": "review",
                "label": "Review",
                "sub_steps": ["pr-open", "ci", "changes-requested", "approved"],
            },
            {"id": "deliver", "label": "Deliver", "sub_steps": ["merged", "deployed"]},
        ],
        "rules": [
            {"step": "deliver.merged", "tool": "Bash", "command": r"\bgh pr merge\b"},
            {"step": "review.pr-open", "tool": "Bash", "command": r"\bgh pr create\b"},
            {"step": "review.ci", "tool": "Bash", "command": r"\bgh (pr checks|run (watch|view))\b"},
            {"step": "develop.security", "tool": "Bash", "command": SECURITY_TOOLS},
            {"step": "develop.test", "tool": "Bash", "command": TEST_RUNNERS},
            {"step": "develop.docs", "tool": EDITS, "path": r"(^|/)docs/|\.mdx?$"},
            {"step": "develop.test", "tool": EDITS, "path": TEST_FILES},
            {"step": "develop.build", "tool": f"{EDITS}|NotebookEdit"},
        ],
    }
)


# --- the loaded model -----------------------------------------------------------------------------------


class AssetDef(BaseModel):
    name: str
    description: str | None = None
    content: str
    files: dict[str, str] = {}
    content_hash: str
    source: str


class McpDef(BaseModel):
    name: str
    description: str | None = None
    url: str
    auth: McpAuth
    scope: str | None = None
    tools: list[str] | None
    content_hash: str
    source: str


TEST_SUFFIX = "_test.rego"


def is_test_file(path: str) -> bool:
    """A bundle's Rego unit test (`*_test.rego`, run by `opa test`): checked, never evaluated or shipped."""
    return path.endswith(TEST_SUFFIX)


class BundleDef(BaseModel):
    name: str
    files: dict[str, str]
    """The rule files the engine evaluates (and the WebAssembly module holds): every `.rego` but the tests."""
    content_hash: str
    source: str = ""
    """The bundle's folder: `policies/<name>`, or `packs/<pack>/policies/<name>` for a pack's."""
    tests: dict[str, str] = {}
    """Its Rego unit tests (`*_test.rego`, TEMPA-087), by path in the folder."""


class NodeDef(BaseModel):
    id: str
    kind: NodeKind
    name: str
    parent: str | None
    path: list[str]
    """Node ids from the tenant down to this node."""
    repos: list[str] = []
    groups: list[GroupBinding] = []
    settings: dict[str, Setting] = {}
    source: str
    lines: dict[str, int] = Field(default_factory=dict, exclude=True)
    """Line numbers of keys in the source file (settings.<key>, repos.<i>), for error messages."""

    @property
    def dotted_path(self) -> str:
        return ".".join(self.path)


class PackRef(BaseModel):
    """A library pack the config subscribed to (TEMPA-118): its `packs/<id>/pack.lock`."""

    id: str
    version: str
    publisher: str
    bundle: str
    node: str | None = None
    assets: dict[str, list[str]] = {}
    """The pack's assets by settings key (standards, skills, ...); MCP templates only once filled in."""
    source: str


class TenantDef(BaseModel):
    id: str
    name: str
    default_node: str | None
    profile_ttl_seconds: int
    retention_days: dict[str, int]


class ConfigModel(BaseModel):
    tenant: TenantDef
    nodes: dict[str, NodeDef]
    """All nodes including the tenant root, keyed by id, in depth-first path order (parents first)."""
    standards: dict[str, AssetDef] = {}
    skills: dict[str, AssetDef] = {}
    commands: dict[str, AssetDef] = {}
    agents: dict[str, AssetDef] = {}
    mcp: dict[str, McpDef] = {}
    policies: dict[str, BundleDef] = {}
    steps: StepsFile = DEFAULT_STEPS
    """The SDLC step model: steps.yaml, or the default."""
    packs: dict[str, PackRef] = {}
    """Library packs the tenant subscribed to (`packs/<id>/`, TEMPA-118); their assets are in the dicts above
    like the config's own."""

    @model_validator(mode="after")
    def _canonical_node_order(self) -> "ConfigModel":
        # Snapshots go through JSONB, which does not keep key order; the tree order must survive that.
        self.nodes = dict(sorted(self.nodes.items(), key=lambda item: item[1].path))
        return self

    def assets_of(self, kind: str) -> dict[str, Any]:
        by_kind: dict[str, dict[str, Any]] = {
            "standard": self.standards,
            "skill": self.skills,
            "command": self.commands,
            "agent": self.agents,
            "mcp": self.mcp,
            "bundle": self.policies,
        }
        return by_kind[kind]

    def ancestors(self, node_id: str) -> list[NodeDef]:
        """The node's chain from the tenant root down to and including the node."""
        return [self.nodes[n] for n in self.nodes[node_id].path]
