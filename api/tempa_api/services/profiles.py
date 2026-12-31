"""Serving effective profiles: resolve (cached per user, repo, config version and harness), stamp, sign."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tempa_api import providers
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, KillListEntry, Node, Profile, User
from tempa_api.profile import (
    KilledAsset,
    UserContext,
    may_use_node,
    minimal,
    normalize_remote,
    resolve,
    resolve_node,
)
from tempa_api.profile.signing import SigningKey, sign_profile
from tempa_api.schema.profile import Profile as ProfileModel
from tempa_api.services import policy_modules, rollout_state, tenant_settings
from tempa_api.services.config import live_model
from tempa_config.model import ConfigModel

# Stamped per request, so they are not part of the cached body.
_TIMES = ("issued_at", "expires_at", "signature")


class NoLiveConfig(Exception):
    pass


class SigningNotConfigured(Exception):
    pass


class NotAPerson(Exception):
    """The caller is no person with a profile (a config token, TEMPA-083): 403, never a 500."""


@dataclass(frozen=True)
class Served:
    profile: dict[str, Any]
    matched_by: str
    node: str
    cached: bool


def killed_assets(session: Session, tenant_id: str) -> frozenset[KilledAsset]:
    rows = session.execute(
        select(KillListEntry.asset_kind, KillListEntry.asset_name).where(KillListEntry.tenant_id == tenant_id)
    )
    return frozenset(KilledAsset(kind, name) for kind, name in rows)


def signing_key(settings: Settings) -> SigningKey:
    if not settings.signing_private_key:
        raise SigningNotConfigured("TEMPA_SIGNING_PRIVATE_KEY is not configured")
    return SigningKey.from_seed(settings.signing_key_id, settings.signing_private_key)


def user_context(session: Session, user: User, groups: frozenset[str] = frozenset()) -> UserContext:
    default = session.get(Node, user.default_node_id).key if user.default_node_id else None  # type: ignore[union-attr]
    return UserContext(id=str(user.id), groups=groups, default_node=default)


def member_nodes(principal: Principal) -> frozenset[str]:
    """The nodes the caller holds a role on (TEMPA-215), for `may_use_node`."""
    return frozenset(b.path[-1] for b in principal.bindings if b.path)


def caller_context(session: Session, principal: Principal) -> UserContext:
    """The caller as the resolver sees them, with the nodes a repo may put them on."""
    user = session.get(User, principal.user_id)
    if principal.via == "config_token" or user is None:
        raise NotAPerson("config tokens have no profile; use a device or a signed-in person")
    return replace(user_context(session, user, principal.groups), member_nodes=member_nodes(principal))


def may_serve_node(session: Session, principal: Principal, model: ConfigModel, node_key: str) -> bool:
    """Whether a repo may give the caller this node's profile (TEMPA-215); checked again before an MCP
    session reveals an endpoint's credentials."""
    return node_key in model.nodes and may_use_node(model, caller_context(session, principal), node_key)


@dataclass(frozen=True)
class Effective:
    profile: ProfileModel
    """Stamped with issued_at/expires_at, not signed."""
    model: ConfigModel
    matched_by: str
    node: str
    cached: bool
    via: rollout_state.Via = "live"
    """Where the profile comes from (TEMPA-091): the live version, a staged rollout's, or a kill switch."""


def apply_mcp_urls(
    session: Session, settings: Settings, tenant_id: str, profile: ProfileModel
) -> ProfileModel:
    """The tenant's MCP endpoint urls (`mcp_urls` in its settings, TEMPA-052) on top of the config repo's, for
    example a company documentation server per environment (when environments share one config repo). The
    home tenant falls back to `TEMPA_MCP_URLS`."""
    urls = tenant_settings.load(session, settings, tenant_id).mcp_urls
    for endpoint in profile.mcp:
        if endpoint.name in urls:
            endpoint.url = urls[endpoint.name]
    return profile


def apply_plan(session: Session, settings: Settings, tenant_id: str, profile: ProfileModel) -> ProfileModel:
    """The plan's word on the profile's settings (#678): without the decision trail entitlement the
    `decision_trail` setting is off whatever the config says, with `needs_plan` naming the plan that has it,
    so the CLI captures nothing and the developer sees why."""
    setting = profile.settings.get(providers.DECISION_TRAIL)
    if setting is None:
        return profile
    access = providers.active().entitlements.decision_trail(session, settings, tenant_id)
    if access.allowed:
        return profile
    profile.settings[providers.DECISION_TRAIL] = setting.model_copy(
        update={"value": False, "needs_plan": access.needs_plan}
    )
    return profile


def apply_tenant(session: Session, settings: Settings, tenant_id: str, profile: ProfileModel) -> ProfileModel:
    """What the tenant's settings and plan change in a resolved profile: its MCP urls and its plan."""
    return apply_plan(session, settings, tenant_id, apply_mcp_urls(session, settings, tenant_id, profile))


def mcp_endpoint_url(session: Session, settings: Settings, tenant_id: str, name: str) -> str | None:
    """The url the tenant's MCP endpoint `name` has now: its `mcp_urls` entry, else the live config's."""
    override = tenant_settings.load(session, settings, tenant_id).mcp_urls.get(name)
    if override:
        return override
    live = live_model(session, tenant_id)
    endpoint = live[1].mcp.get(name) if live else None
    return endpoint.url if endpoint else None


def resolve_picked(
    picked: rollout_state.Pick,
    node_id: str,
    *,
    user: UserContext,
    repo: str | None,
    now: datetime,
    killed: frozenset[KilledAsset],
) -> ProfileModel:
    """The profile `picked` (TEMPA-091) gives the node: resolved from its version (the node forced when that
    version has it), stripped to the minimal profile for a `minimal` kill switch. Not signed."""
    forced = node_id if node_id in picked.model.nodes else None
    profile = resolve(
        picked.model,
        version=picked.label,
        user=user,
        repo=repo,
        now=now,
        killed=killed,
        node_id=forced,
    ).profile
    return minimal(profile, picked.label) if picked.via == "minimal" else profile


def effective_for(
    session: Session,
    settings: Settings,
    principal: Principal,
    repo: str | None,
    harness: str,
    now: datetime,
    root_only: bool = False,
) -> Effective:
    """The caller's effective profile for this repo: from the version their node gets (the live one, a staged
    rollout's on a canary node, or a kill switch's fallback, TEMPA-091), from the cache when it has it.

    The repo picks the node only within the caller's own part of the tree (TEMPA-215, `may_use_node`); the
    node is resolved on every call, so a cached profile of a node the caller may no longer use is not served.

    `root_only` (TEMPA-290, the CLI's strict mode for a repo none of the person's tenants registered, or
    several did and they did not choose): the tenant's root node whatever the repo, without its MCP endpoints
    and with telemetry off (`root_rule`), never cached.
    """
    context = caller_context(session, principal)
    live = live_model(session, principal.tenant_id)
    if live is None:
        raise NoLiveConfig("no config version has been published yet")
    version, model = live
    state = rollout_state.load(session, principal.tenant_id)
    remote = normalize_remote(repo) or ""
    servable = [version.id] + ([state.candidate[0].id] if state.candidate else [])
    cached = session.scalar(
        select(Profile).where(
            Profile.user_id == principal.user_id,
            Profile.repo == remote,
            Profile.config_version_id.in_(servable),
            Profile.harness == harness,
        )
    )
    if root_only:
        found, matched_by, cached = model.nodes[model.tenant.id], ROOT_MATCH, None
    else:
        found, matched_by = resolve_node(model, context, repo)
    node_key = found.id
    picked = rollout_state.pick(state, live, node_key)
    if cached is not None and cached.body["profile"]["node"]["id"] != node_key:
        # Cached for a node the repo no longer gives this caller (a role or the registry changed).
        session.delete(cached)
        session.flush()
        cached = None
    hit = cached is not None and picked.cacheable and cached.config_version_id == picked.version.id
    if cached is not None and hit:
        body = cached.body["profile"]
    else:
        killed = killed_assets(session, principal.tenant_id)
        resolved = resolve_picked(picked, node_key, user=context, repo=repo, now=now, killed=killed)
        body = resolved.model_dump(mode="json", exclude=set(_TIMES))
        if picked.cacheable and not root_only:
            _cache(session, principal, remote, harness, picked.version, body, matched_by)

    stamped = apply_tenant(
        session,
        settings,
        principal.tenant_id,
        ProfileModel.model_validate(
            body
            | {
                "issued_at": now,
                "expires_at": now + timedelta(seconds=picked.model.tenant.profile_ttl_seconds),
            }
        ),
    )
    if root_only:
        stamped = root_rule(stamped)
    return Effective(stamped, picked.model, matched_by, body["node"]["id"], hit, picked.via)


ROOT_MATCH = "root"
"""`matched_by` of a profile served by the root rule (TEMPA-290)."""


def root_only_header(
    x_tempa_root_only: Annotated[
        str | None,
        Header(description="1: the tenant's root profile whatever the repo (TEMPA-290, strict mode)"),
    ] = None,
) -> bool:
    """`X-Tempa-Root-Only: 1` asks for the root rule (`root_rule`); absent: the repo picks the node."""
    if x_tempa_root_only in (None, ""):
        return False
    if x_tempa_root_only != "1":
        raise HTTPException(400, "X-Tempa-Root-Only takes 1, or leave it out")
    return True


RootOnlyDep = Annotated[bool, Depends(root_only_header)]


def root_rule(profile: ProfileModel) -> ProfileModel:
    """The root node's profile for a repo the tenant may not own (TEMPA-290): its standards, guardrails and
    settings apply, but no company context reaches the repo (no MCP endpoints) and nothing about it is sent
    back (telemetry off, prompts and tool details too)."""
    profile.mcp = []
    profile.telemetry.enabled = False
    profile.telemetry.log_prompts = False
    profile.telemetry.log_tool_details = False
    trail = profile.settings.get(providers.DECISION_TRAIL)
    if trail is not None:
        # Nothing about such a repo is sent back: no decision trail either (#678).
        profile.settings[providers.DECISION_TRAIL] = trail.model_copy(update={"value": False})
    return profile


def _cache(
    session: Session,
    principal: Principal,
    remote: str,
    harness: str,
    version: ConfigVersion,
    body: dict[str, Any],
    matched_by: str,
) -> None:
    node_id = session.scalar(
        select(Node.id).where(Node.tenant_id == principal.tenant_id, Node.key == body["node"]["id"])
    )
    # Another request of the same person may cache it at the same time: theirs is the same.
    session.execute(
        insert(Profile)
        .values(
            user_id=principal.user_id,
            repo=remote,
            harness=harness,
            config_version_id=version.id,
            node_id=node_id,
            body={"profile": body, "matched_by": matched_by},
        )
        .on_conflict_do_nothing()
    )
    session.commit()


def serve_profile(
    session: Session,
    settings: Settings,
    principal: Principal,
    repo: str | None,
    harness: str,
    now: datetime,
    root_only: bool = False,
) -> Served:
    key = signing_key(settings)
    eff = effective_for(session, settings, principal, repo, harness, now, root_only)
    # The compiled policies for local evaluation (TEMPA-123); signed with the rest. A kill switch's minimal
    # profile has no bundles to evaluate (TEMPA-091). Signed like every other profile: none goes unsigned.
    module = (
        policy_modules.ensure(session, principal.tenant_id, eff.model.policies)
        if eff.via != "minimal"
        else None
    )
    session.commit()
    if module is not None:
        eff.profile.policies.wasm = policy_modules.descriptor(module)
    # At most one neutral line when the tenant turned it on and is over a plan limit (TEMPA-075); per request,
    # never cached, and never a reason for the profile to fail.
    eff.profile.tenant.notice = providers.active().entitlements.session_notice(
        session, settings, principal.tenant_id
    )
    return Served(
        sign_profile(eff.profile.model_dump(mode="json"), key), eff.matched_by, eff.node, eff.cached
    )


def forget_profiles(session: Session, tenant_id: str | None = None, user_id: Any = None) -> None:
    """Drop cached profiles after something they depend on changed (kill list, a user's roles)."""
    query = delete(Profile)
    if user_id is not None:
        query = query.where(Profile.user_id == user_id)
    elif tenant_id is not None:
        query = query.where(Profile.user_id.in_(select(User.id).where(User.tenant_id == tenant_id)))
    session.execute(query)
