"""Effective profiles: signed for the CLI, and the admin view of a node's profile with the why trace."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.auth.deps import PrincipalDep, check, rate_limited
from tempa_api.auth.principal import Path, Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.coverage import profile_coverage
from tempa_api.db import SessionDep
from tempa_api.db.models import Node, Profile, User
from tempa_api.policy_engine import decide, trace
from tempa_api.profile import Chains, UserContext, chains, normalize_remote
from tempa_api.profile.cloud_agent import NoPolicyModule, cloud_agent_bundle
from tempa_api.profile.signing import sign_profile
from tempa_api.routes.fleet import CliVersionHeader, PersonDep, cli_update_headers
from tempa_api.schema.event import TempaEvent
from tempa_api.schema.profile import Profile as ProfileModel
from tempa_api.services import rollout_state
from tempa_api.services.config import live_model
from tempa_api.services.profiles import (
    Effective,
    NoLiveConfig,
    NotAPerson,
    RootOnlyDep,
    SigningNotConfigured,
    apply_tenant,
    effective_for,
    killed_assets,
    resolve_picked,
    serve_profile,
    signing_key,
    user_context,
)
from tempa_api.services.tree import node_paths
from tempa_config.model import ConfigModel
from tempa_config.samples import SHELL_TOOL

router = APIRouter(prefix="/v1", tags=["profile"])

Harness = Literal["claude-code", "codex", "gemini-cli", "copilot", "antigravity"]
REPO_MAX = 500
RECENT_REPOS = 20
"""How many of the caller's recent repos My profile offers (TEMPA-258)."""


@router.get("/profile", dependencies=[Depends(rate_limited("profile"))])
def get_profile(
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    harness: Harness,
    repo: Annotated[
        str | None, Query(description="git remote of the working directory; empty outside git")
    ] = None,
    cli_version: CliVersionHeader = None,
    root_only: RootOnlyDep = False,
) -> JSONResponse:
    """The signed effective profile for the caller in this repo, with `X-Tempa-Cli-Update` when the CLI
    should update (TEMPA-114). With `X-Tempa-Root-Only: 1` the tenant's root profile without MCP endpoints
    and with telemetry off, whatever the repo (TEMPA-290, `X-Tempa-Matched-By: root`)."""
    try:
        served = serve_profile(session, settings, principal, repo, harness, datetime.now(UTC), root_only)
    except NoLiveConfig as exc:
        raise HTTPException(503, str(exc)) from exc
    except SigningNotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except NotAPerson as exc:
        raise HTTPException(403, str(exc)) from exc
    return JSONResponse(
        served.profile,
        headers={
            "X-Tempa-Node": served.node,
            "X-Tempa-Matched-By": served.matched_by,
            "Cache-Control": "no-store",
            **cli_update_headers(session, settings, principal.tenant_id, cli_version),
        },
    )


@router.get("/cloud-agent/bundle", dependencies=[Depends(rate_limited("profile"))])
def get_cloud_agent_bundle(
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    repo: Annotated[str, Query(min_length=1, max_length=500, description="git remote of the repo")],
    cli_version: Annotated[str, Query(pattern=r"^[0-9A-Za-z.+-]{1,40}$")] = "unknown",
) -> JSONResponse:
    """The Copilot cloud agent's offline bundle for this repo, built from the caller's signed profile and
    signed with the profile signing key (TEMPA-226). `tempa copilot cloud-agent enable` commits it unchanged;
    the hook in the repo verifies it against the key pinned in the hooks file. 503 without a signing key or a
    published config; 409 when the profile has no compiled policy module."""
    now = datetime.now(UTC)
    try:
        served = serve_profile(session, settings, principal, repo, "copilot", now)
        bundle = cloud_agent_bundle(served.profile, cli_version, now)
        key = signing_key(settings)
    except (NoLiveConfig, SigningNotConfigured) as exc:
        raise HTTPException(503, str(exc)) from exc
    except NoPolicyModule as exc:
        raise HTTPException(409, str(exc)) from exc
    return JSONResponse(sign_profile(bundle, key), headers={"Cache-Control": "no-store"})


def node_profile(
    node_id: str, principal: Principal, session: Session, settings: Settings, user: str | None
) -> tuple[ProfileModel, ConfigModel]:
    """The unsigned effective profile of a node (optionally as one user sees it), after the scope check."""
    return resolve_node_profile(
        session,
        settings,
        principal.tenant_id,
        node_id,
        user,
        authorize=lambda path: check(principal, Permission.PROFILE_READ, path),
    )


def resolve_node_profile(
    session: Session,
    settings: Settings,
    tenant_id: str,
    node_id: str,
    user: str | None = None,
    *,
    authorize: Callable[[Path], None],
) -> tuple[ProfileModel, ConfigModel]:
    """The unsigned effective profile of a node of `tenant_id` as a developer there gets it: from the live
    version, a staged rollout's version on a canary node, or a kill switch's fallback (TEMPA-091). `authorize`
    checks the node's path first (raising when the caller may not see it). The operator's support view
    (TEMPA-057) reads it through a session bound to the tenant, read-only."""
    node = session.scalar(select(Node).where(Node.tenant_id == tenant_id, Node.key == node_id))
    if node is None:
        raise HTTPException(404, "no such node")
    authorize(node_paths(session, tenant_id)[node.id])
    live = live_model(session, tenant_id)
    if live is None:
        raise HTTPException(503, "no config version has been published yet")
    if node_id not in live[1].nodes:
        raise HTTPException(404, "no such node in the live version")
    context = None
    if user is not None:
        row = session.scalar(select(User).where(User.tenant_id == tenant_id, User.email == user.lower()))
        if row is None:
            raise HTTPException(404, "no such user")
        context = user_context(session, row)
    picked = rollout_state.pick(rollout_state.load(session, tenant_id), live, node_id)
    profile = resolve_picked(
        picked,
        node_id,
        user=context or UserContext(),
        repo=None,
        now=datetime.now(UTC),
        killed=killed_assets(session, tenant_id),
    )
    return apply_tenant(session, settings, tenant_id, profile), picked.model


def effective_json(node_id: str, profile: ProfileModel, model: ConfigModel) -> dict[str, Any]:
    body = profile.model_dump(mode="json")
    found = item_chains(node_id, profile, model)
    return {
        "node": node_id,
        "version": profile.version,
        "profile": body,
        "sources": effective_sources(model, body),
        "coverage": profile_coverage(profile),
        "chains": _chains_json(found) if found else None,
        "rule_sources": found.rules if found else None,
    }


def item_chains(node_id: str, profile: ProfileModel, model: ConfigModel) -> Chains | None:
    """Every level on the node's path that touched each item (TEMPA-273); None for the minimal profile of a
    kill switch, which takes nothing from the config, and for a node the version does not have."""
    if node_id not in model.nodes or profile.version.startswith(rollout_state.MINIMAL_LABEL):
        return None
    return chains(model, node_id, profile.version)


def _chains_json(found: Chains) -> dict[str, Any]:
    return {
        section: {
            name: {"present": chain.present, "steps": [asdict(s) for s in chain.steps]}
            for name, chain in items.items()
        }
        for section, items in found.items.items()
    }


@router.get("/nodes/{node_id}/effective")
def effective_profile(
    node_id: str,
    principal: PrincipalDep,
    settings: SettingsDep,
    session: SessionDep,
    user: Annotated[str | None, Query(description="e-mail of a user, for their view of this node")] = None,
) -> dict[str, Any]:
    """What a developer working on this node gets, with where every item comes from and how each harness
    carries it (`coverage`: enforced, degraded with the rule, or advisory; docs/harnesses.md). Not signed."""
    profile, model = node_profile(node_id, principal, session, settings, user)
    return effective_json(node_id, profile, model)


class ExplainEvent(BaseModel):
    tool: str | None = Field(
        default=None, min_length=1, max_length=200, description="Harness tool name, for example Bash"
    )
    command: str | None = Field(
        default=None,
        min_length=1,
        max_length=10_000,
        description="A shell command: short for tool Bash with input {command}",
    )
    input: dict[str, Any] = Field(default_factory=dict, description="Tool input, for example a command")
    type: Literal["tool.pre", "tool.post"] = "tool.pre"

    @model_validator(mode="after")
    def one_event(self) -> "ExplainEvent":
        if (self.tool is None) == (self.command is None):
            raise ValueError("give either a tool (with its input) or a command")
        return self

    def tool_json(self) -> dict[str, Any]:
        if self.command is not None:
            return {"name": SHELL_TOOL, "kind": "shell", "input": {"command": self.command}}
        return {"name": self.tool, "input": self.input}


class ExplainRequest(ExplainEvent):
    user: str | None = Field(default=None, description="e-mail of a user, for their view of the node")


class MyExplainRequest(ExplainEvent):
    """Explain against your own profile (TEMPA-258): no `user`, so it is never someone else's view."""

    model_config = ConfigDict(extra="forbid")

    repo: str | None = Field(
        default=None, max_length=REPO_MAX, description="git remote of the repo; none for your default team"
    )


def explain_json(
    body: ExplainEvent, node_id: str, user: str | None, profile: ProfileModel, model: ConfigModel
) -> dict[str, Any]:
    """The decision `decide` makes for the event on this profile, the bundles that were evaluated and the
    trace of how the decision comes about (the tool's kind, what each bundle says on its own, each command of
    a shell line), as a draft's explain shows it."""
    event = TempaEvent.model_validate(
        {
            "type": body.type,
            "harness": "claude-code",
            "harness_version": "explain",
            "session_id": "explain",
            "cwd": "/workspace",
            "tool": body.tool_json(),
        }
    )
    decision = decide(event, profile, model.policies)
    return {
        "node": node_id,
        "user": user,
        "version": profile.version,
        "bundles": [{"name": b.name, "why": b.why.model_dump()} for b in profile.policies.bundles],
        "default_decision": profile.policies.default_decision,
        # The policy exceptions on the node (TEMPA-278), with where each comes from.
        "exceptions": [e.model_dump(mode="json") for e in profile.policies.exceptions or []],
        "decision": decision.model_dump(mode="json"),
        "trace": trace(event, profile, model.policies),
    }


@router.post("/nodes/{node_id}/explain")
def explain_decision(
    node_id: str, body: ExplainRequest, principal: PrincipalDep, settings: SettingsDep, session: SessionDep
) -> dict[str, Any]:
    """Replays one action against a node's live profile (optionally as one of its people sees it)."""
    profile, model = node_profile(node_id, principal, session, settings, body.user)
    return explain_json(body, node_id, body.user, profile, model)


# --- My profile (TEMPA-258): the caller's own, whatever their roles ---------------------------------------


def my_effective(
    session: Session, settings: Settings, principal: Principal, repo: str | None, harness: str
) -> Effective:
    """The caller's own effective profile for the repo, as the CLI gets it (`effective_for`). Only ever the
    caller's: there is no parameter for anyone else (OWASP ASVS V4)."""
    try:
        return effective_for(session, settings, principal, repo, harness, datetime.now(UTC))
    except NoLiveConfig as exc:
        raise HTTPException(503, str(exc)) from exc
    except NotAPerson as exc:
        raise HTTPException(403, str(exc)) from exc


def recent_repos(session: Session, principal: Principal) -> list[str]:
    """The repos the caller's profile was fetched for lately (their cached profiles), the newest first."""
    latest = func.max(Profile.created_at)
    rows = session.execute(
        select(Profile.repo, latest)
        .where(Profile.user_id == principal.user_id, Profile.repo != "")
        .group_by(Profile.repo)
        .order_by(latest.desc())
        .limit(RECENT_REPOS)
    )
    return [repo for repo, _ in rows]


@router.get("/me/profile")
def my_profile(
    principal: PersonDep,
    settings: SettingsDep,
    session: SessionDep,
    repo: Annotated[
        str | None,
        Query(max_length=REPO_MAX, description="git remote of the repo; none for your default team"),
    ] = None,
    harness: Harness = "claude-code",
) -> dict[str, Any]:
    """Your own effective profile for a repo, as your CLI gets it (TEMPA-258): every item with the level that
    set it, the chain per item, the source of every rule and the coverage per harness; `matched_by` says how
    the repo picked the node (repo, default_team, tenant_default, tenant) and `repos` the repos you used
    lately. Anyone signed in as a person; only their own (403 for a config token, 503 before a publish)."""
    eff = my_effective(session, settings, principal, repo, harness)
    return effective_json(eff.node, eff.profile, eff.model) | {
        "repo": normalize_remote(repo),
        "matched_by": eff.matched_by,
        "harness": harness,
        "repos": recent_repos(session, principal),
    }


@router.post("/me/explain")
def explain_my_decision(
    body: MyExplainRequest, principal: PersonDep, settings: SettingsDep, session: SessionDep
) -> dict[str, Any]:
    """Replays one action against your own profile for a repo (TEMPA-258): what Tempa decides for it and
    why. Only your own; a `user` is refused (422)."""
    eff = my_effective(session, settings, principal, body.repo, "claude-code")
    return explain_json(body, eff.node, None, eff.profile, eff.model) | {"matched_by": eff.matched_by}


def effective_sources(model: ConfigModel, profile: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Config repo paths of the profile's assets and of the nodes in its why, so tempa-web can link them."""
    sources: dict[str, dict[str, str]] = {}
    for kind in ("standards", "skills", "commands", "agents", "mcp"):
        defs: dict[str, Any] = getattr(model, kind)
        sources[kind] = {i["name"]: defs[i["name"]].source for i in profile[kind] if i["name"] in defs}
    sources["policies"] = {b["name"]: f"policies/{b['name']}" for b in profile["policies"]["bundles"]}
    sources["nodes"] = {n.dotted_path: n.source for n in model.ancestors(profile["node"]["id"])}
    return sources
