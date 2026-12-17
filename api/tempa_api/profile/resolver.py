"""Profile resolution: (config version, user, repo) → the effective profile with a why per item.

Pure: no I/O, no clock. Everything it needs comes in as arguments, so every mode combination is easy to
test. The validator (tempa_config) rejects configs that break the mode rules; the resolver still enforces
them, so a bad override can never loosen a profile.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from tempa_api.profile.repo import normalize_remote
from tempa_api.schema.profile import (
    Asset,
    McpEndpoint,
    NodeRef,
    OfflineRules,
    Permissions,
    Policies,
    PolicyBundle,
    PolicyException,
    Profile,
    Setting,
    Step,
    StepRule,
    Steps,
    SubStep,
    Telemetry,
    TenantRef,
    Why,
)
from tempa_config.catalogue import SCALAR_DEFAULTS as CATALOGUE_DEFAULTS
from tempa_config.model import (
    COLLECTION_KEYS,
    PERMISSIONS_KEY,
    SCALAR_KEYS,
    CollectionSetting,
    ConfigModel,
    NodeDef,
    PermissionsSetting,
    PolicyExceptionsSetting,
    ScalarSetting,
)

# Read-only tools the CLI may allow on its own, without a remote decision.
OFFLINE_ALLOW_TOOLS = ["Read", "Glob", "Grep", "LS", "NotebookRead", "TodoWrite"]

# The single-value settings' defaults come from the settings catalogue (TEMPA-085), the one description of
# every setting.
SCALAR_DEFAULTS: dict[str, Any] = CATALOGUE_DEFAULTS


def offline_rules(fail_mode: str) -> OfflineRules:
    """What the CLI decides without an answer from the control plane (TEMPA-294): the read-only tools are
    allowed; every other call is asked, or denied when the `fail_mode` setting is `closed`."""
    if fail_mode == "closed":
        return OfflineRules(allow_tools=OFFLINE_ALLOW_TOOLS, default_decision="deny")
    return OfflineRules(allow_tools=OFFLINE_ALLOW_TOOLS, default_decision="ask")


def work_board_visibility(profile: Profile) -> str:
    """`team` or `named` (TEMPA-035): whether the work board may show this profile's user by name."""
    setting = profile.settings.get("work_board")
    value = setting.value if setting else None
    return "named" if isinstance(value, dict) and value.get("visibility") == "named" else "team"


@dataclass(frozen=True)
class UserContext:
    id: str | None = None
    groups: frozenset[str] = frozenset()
    """Entra group object ids the user is a member of."""
    default_node: str | None = None
    """The default team last synced from Entra; used when the caller has no group list (the CLI)."""
    member_nodes: frozenset[str] | None = None
    """The nodes the user holds a role on (TEMPA-215). A node the repo registry names counts only when it lies
    in one of their subtrees, their default team's or one of their Entra groups'. None: no such check (an
    admin's preview of a node, the pure tests); a real caller always has a set, perhaps empty."""


@dataclass(frozen=True)
class KilledAsset:
    kind: str
    """standard, skill, command, agent, mcp or bundle."""
    name: str


@dataclass
class _Collection:
    items: dict[str, Why] = field(default_factory=dict)
    locked_at: str | None = None


@dataclass
class Resolution:
    profile: Profile
    node: NodeDef
    matched_by: str
    """How the node was chosen: repo, default_team, tenant_default or tenant."""


def may_use_node(model: ConfigModel, user: UserContext, node_id: str) -> bool:
    """Whether a repo may put the user on this node (TEMPA-215): the node lies in a subtree where they hold a
    role, under their default team, or under a node one of their Entra groups is bound to. A repo's
    registration alone never moves someone into another team's profile (and its MCP credentials)."""
    if user.member_nodes is None:
        return True
    allowed = user.member_nodes | ({user.default_node} if user.default_node else set())
    return any(
        level.id in allowed or any(g.id in user.groups for g in level.groups)
        for level in model.ancestors(node_id)
    )


def resolve_node(model: ConfigModel, user: UserContext, repo: str | None) -> tuple[NodeDef, str]:
    """Repo registry first (only a node the user may use, `may_use_node`), then the user's default team,
    then the tenant default, then the tenant."""
    normalized = normalize_remote(repo)
    if normalized is not None:
        for node in model.nodes.values():
            if normalized in (normalize_remote(r) for r in node.repos) and may_use_node(model, user, node.id):
                return node, "repo"
    if user.default_node is not None and user.default_node in model.nodes:
        return model.nodes[user.default_node], "default_team"
    for node in model.nodes.values():
        if any(g.default and g.id in user.groups for g in node.groups):
            return node, "default_team"
    default = model.tenant.default_node
    if default is not None and default in model.nodes:
        return model.nodes[default], "tenant_default"
    return model.nodes[model.tenant.id], "tenant"


def resolve(
    model: ConfigModel,
    *,
    version: str,
    user: UserContext,
    repo: str | None,
    now: datetime,
    killed: frozenset[KilledAsset] = frozenset(),
    node_id: str | None = None,
) -> Resolution:
    """`node_id` forces the node (the admin "effective profile of this node" view) instead of resolving it."""
    if node_id is not None:
        node, matched_by = model.nodes[node_id], "requested"
    else:
        node, matched_by = resolve_node(model, user, repo)
    walked = _walk(model, node.id, version)
    collections, scalars = walked.collections, walked.scalars

    def alive(kind: str, name: str) -> bool:
        return KilledAsset(kind, name) not in killed

    def assets(key: str) -> list[Asset]:
        kind = COLLECTION_KEYS[key]
        known = model.assets_of(kind)
        return [
            Asset(
                name=name,
                description=known[name].description,
                content=known[name].content,
                files=known[name].files or None,
                content_hash=known[name].content_hash,
                why=why,
            )
            for name, why in collections[key].items.items()
            if name in known and alive(kind, name)
        ]

    def scalar(key: str) -> Any:
        return scalars[key][0] if key in scalars else SCALAR_DEFAULTS[key]

    # Every single-value setting is listed with its why; unset ones show the built-in default at the tenant.
    default_why = Why(node=model.nodes[model.tenant.id].dotted_path, mode="open", version=version)
    settings = {
        key: Setting(value=scalar(key), why=scalars[key][1] if key in scalars else default_why)
        for key in SCALAR_KEYS
    }

    profile = Profile(
        version=version,
        issued_at=now,
        expires_at=now + timedelta(seconds=model.tenant.profile_ttl_seconds),
        tenant=TenantRef(id=model.tenant.id, name=model.tenant.name),
        node=NodeRef(id=node.id, path=node.dotted_path, kind=node.kind),
        repo=normalize_remote(repo),
        user=user.id,
        standards=assets("standards"),
        skills=assets("skills"),
        commands=assets("commands"),
        agents=assets("agents"),
        policies=Policies(
            bundles=[
                PolicyBundle(name=name, why=why)
                for name, why in collections["policies"].items.items()
                if name in model.policies and alive("bundle", name)
            ],
            default_decision=scalar("default_decision"),
            allow_external_mcp=bool(scalar("allow_external_mcp")),
            exceptions=walked.exceptions or None,
        ),
        mcp=[
            McpEndpoint(
                name=name,
                description=model.mcp[name].description,
                url=model.mcp[name].url,
                auth=model.mcp[name].auth,
                tools=model.mcp[name].tools,
                why=why,
            )
            for name, why in collections["mcp"].items.items()
            if name in model.mcp and alive("mcp", name)
        ],
        permissions=Permissions(**walked.permissions),
        settings=settings,
        telemetry=Telemetry(
            enabled=bool(scalar("telemetry")),
            log_prompts=bool(scalar("log_prompts")),
            log_tool_details=bool(scalar("log_tool_details")),
        ),
        offline=offline_rules(scalar("fail_mode")),
        steps=_steps(model),
    )
    return Resolution(profile=profile, node=node, matched_by=matched_by)


MINIMAL_DEFAULT_DECISION = "ask"
"""What a kill switch's minimal profile decides for every tool call: a person confirms it."""


def minimal(profile: Profile, version: str) -> Profile:
    """The safe minimal profile a kill switch serves (TEMPA-091), from the profile the node would get: the
    same tenant, node, repo, user, validity and step model, and nothing from the config. No standards, skills,
    commands, subagents, MCP endpoints, policy bundles or permission rules; every tool call is asked
    (`default_decision: ask`); telemetry without prompt text or tool details; the node's `fail_mode`, which
    can only make it stricter (TEMPA-294); every other setting its default. `version` names the switch, so
    the CLI, the audit log and support see what it runs on."""
    root = profile.node.path.split(".")[0]
    why = Why(node=root, mode="locked", version=version)
    fail_mode = profile.settings["fail_mode"].value if "fail_mode" in profile.settings else "ask"
    values = SCALAR_DEFAULTS | {
        "default_decision": MINIMAL_DEFAULT_DECISION,
        "fail_mode": fail_mode,
        "log_prompts": False,
        "log_tool_details": False,
    }
    return profile.model_copy(
        update={
            "version": version,
            "standards": [],
            "skills": [],
            "commands": [],
            "agents": [],
            "mcp": [],
            "policies": Policies(
                bundles=[],
                default_decision=MINIMAL_DEFAULT_DECISION,
                allow_external_mcp=bool(SCALAR_DEFAULTS["allow_external_mcp"]),
            ),
            "permissions": Permissions(allow=[], ask=[], deny=[]),
            "settings": {key: Setting(value=values[key], why=why) for key in SCALAR_KEYS},
            "telemetry": Telemetry(
                enabled=profile.telemetry.enabled, log_prompts=False, log_tool_details=False
            ),
            "offline": offline_rules(fail_mode),
            "signature": None,
        }
    )


def _steps(model: ConfigModel) -> Steps:
    return Steps(
        steps=[
            Step(
                id=s.id,
                label=s.label or s.id.capitalize(),
                sub_steps=[SubStep(id=sub.id, label=sub.label or sub.id.capitalize()) for sub in s.sub_steps],
            )
            for s in model.steps.steps
        ],
        rules=[StepRule(**r.model_dump()) for r in model.steps.rules],
    )


@dataclass(frozen=True)
class ChainStep:
    """One level on the path that touches an item (TEMPA-273)."""

    node: str
    """The level's dotted path."""
    action: str
    """added; overridden (an open item set again: its why moves here); removed; locked (the level locks the
    whole list the item is in); kept (added again, but it stays with the level above, whose mode forbids the
    move); set (a single-value setting); refused (the change does not apply: a lock or the mode above
    forbids it)."""
    mode: str
    """The mode the level sets."""


@dataclass
class ItemChain:
    steps: list[ChainStep] = field(default_factory=list)
    present: bool = False
    """Whether the item is still there after the last level (before the kill list)."""


@dataclass
class Chains:
    """Per item every level on the path that added, removed, overrode or locked it, items removed on the way
    included, and the level that set each harness permission rule."""

    items: dict[str, dict[str, ItemChain]]
    """Section (standards, skills, commands, agents, mcp, policies, settings) to item name to its chain."""
    rules: dict[str, dict[str, str]]
    """allow, ask and deny to rule to the dotted path of the level that set it."""


@dataclass
class _Walk:
    collections: dict[str, _Collection]
    scalars: dict[str, tuple[Any, Why]]
    permissions: dict[str, list[str]]
    chains: Chains
    exceptions: list[PolicyException] = field(default_factory=list)
    """The policy exceptions (TEMPA-278): every level's entries, down to the first that locks the setting."""


@dataclass
class _Permissions:
    rules: dict[str, list[str]] = field(default_factory=lambda: {"allow": [], "ask": [], "deny": []})
    sources: dict[str, dict[str, str]] = field(default_factory=lambda: {"allow": {}, "ask": {}, "deny": {}})
    locked: bool = False


def chains(model: ConfigModel, node_id: str, version: str) -> Chains:
    """The chain of every item on the node's path, from the same walk `resolve` makes (TEMPA-273). Pure."""
    return _walk(model, node_id, version).chains


def _walk(model: ConfigModel, node_id: str, version: str) -> _Walk:
    """Apply every level from the tenant down to the node, recording what each level does to each item."""
    collections = {key: _Collection() for key in COLLECTION_KEYS}
    logs: dict[str, dict[str, ItemChain]] = {key: {} for key in [*COLLECTION_KEYS, "settings"]}
    scalars: dict[str, tuple[Any, Why]] = {}
    scalar_locked: set[str] = set()
    permissions = _Permissions()
    exceptions: list[PolicyException] = []
    exceptions_locked = False
    for level in model.ancestors(node_id):
        for key, setting in level.settings.items():
            why = Why(node=level.dotted_path, mode=setting.mode, version=version)
            if isinstance(setting, PolicyExceptionsSetting):
                # Exceptions loosen, so a locked level ends the list: nothing below it adds one.
                if not exceptions_locked:
                    exceptions += [PolicyException(**e.model_dump(), why=why) for e in setting.add]
                exceptions_locked = exceptions_locked or setting.mode == "locked"
            elif isinstance(setting, CollectionSetting) and key in collections:
                _apply_collection(collections[key], key, setting, why, logs[key])
            elif isinstance(setting, PermissionsSetting) and key == PERMISSIONS_KEY:
                _apply_permissions(permissions, setting, level.dotted_path)
            elif isinstance(setting, ScalarSetting) and key in SCALAR_KEYS:
                log = logs["settings"].setdefault(key, ItemChain())
                _apply_scalar(scalars, scalar_locked, key, setting, why, log)
    for key, state in collections.items():
        for name, chain in logs[key].items():
            chain.present = name in state.items
    for name, chain in logs["settings"].items():
        chain.present = name in scalars
    chained = Chains(items=logs, rules=permissions.sources)
    return _Walk(collections, scalars, permissions.rules, chained, exceptions)


def _apply_permissions(state: _Permissions, setting: PermissionsSetting, node: str) -> None:
    """Rules combine strictest-wins: below a lock only ask and deny rules may still be added."""
    for kind in ("ask", "deny") if state.locked else ("allow", "ask", "deny"):
        for rule in getattr(setting, kind):
            if rule not in state.rules[kind]:
                state.rules[kind].append(rule)
                state.sources[kind][rule] = node
    state.locked = state.locked or setting.mode == "locked"


def _apply_scalar(
    scalars: dict[str, tuple[Any, Why]],
    locked: set[str],
    key: str,
    setting: ScalarSetting,
    why: Why,
    log: ItemChain,
) -> None:
    if key in locked:
        log.steps.append(ChainStep(why.node, "refused", setting.mode))
        return
    log.steps.append(ChainStep(why.node, "overridden" if key in scalars else "set", setting.mode))
    scalars[key] = (setting.value, why)
    if setting.mode == "locked":
        locked.add(key)


def _apply_collection(
    state: _Collection, key: str, setting: CollectionSetting, why: Why, log: dict[str, ItemChain]
) -> None:
    def step(name: str, action: str) -> None:
        log.setdefault(name, ItemChain()).steps.append(ChainStep(why.node, action, setting.mode))

    if state.locked_at is not None:
        # Below a lock only policy bundles may still be added: that can only tighten guardrails.
        for name in setting.remove:
            step(name, "refused")
        for name in setting.add:
            if key != "policies":
                step(name, "refused")
            elif name in state.items:
                step(name, "kept")
            else:
                state.items[name] = why
                step(name, "added")
        return
    for name in setting.remove:
        current = state.items.get(name)
        if current is None:
            continue
        if current.mode == "open":
            del state.items[name]
        step(name, "removed" if current.mode == "open" else "refused")
    for name in setting.add:
        current = state.items.get(name)
        if current is None or current.mode == "open":
            # Re-adding an open item moves its why to this level; locked/extendable items keep theirs.
            step(name, "added" if current is None else "overridden")
            state.items[name] = why
        else:
            step(name, "kept")
    if setting.mode == "locked":
        state.locked_at = why.node
        for name in state.items:
            if name not in setting.add:
                step(name, "locked")
