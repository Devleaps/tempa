"""The tree, as far as the caller may see it."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import PrincipalDep, check, rate_limited, require_any
from tempa_api.auth.principal import Permission, Principal, is_within
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Node, Repo, Tenant
from tempa_api.modules.loader import installed
from tempa_api.profile.repo import normalize_remote
from tempa_api.services import tenant_settings
from tempa_api.services.accounts import TenantMembership, tenants_of
from tempa_api.services.config import live_model
from tempa_api.services.node_counts import node_counts
from tempa_api.services.profiles import may_serve_node
from tempa_api.services.tree import node_paths
from tempa_api.tenancy import mode, outside_pin, pinned_tenant
from tempa_config.model import ConfigModel

router = APIRouter(prefix="/v1", tags=["admin"])

TreeReader = Annotated[Principal, Depends(require_any(Permission.TREE_READ))]


@router.post("/auth/login")
def login(principal: PrincipalDep, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """Called by tempa-web once after the Entra sign-in, and after switching to another of the person's
    tenants (TEMPA-066, with `X-Tempa-Tenant`), so each login lands in the audit log of the tenant it
    enters. A partner's person opening one of its clients (TEMPA-252) is marked with the partner, so the
    client's audit log tells a partner's work apart from its own people's."""
    switched = principal.signin_tenant not in (None, principal.tenant_id)
    details: dict[str, Any] | None = None
    if switched:
        details = {"signed_in_to": principal.signin_tenant}
        partner = session.scalar(select(Tenant.partner_id).where(Tenant.id == principal.tenant_id))
        if partner is not None and partner == principal.signin_tenant:
            details["partner"] = partner
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.LOGIN,
        channel="web",
        details=details,
    )
    session.commit()
    return me(principal, session, settings)


@router.get("/me")
def me(principal: PrincipalDep, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    effective = tenant_settings.load(session, settings, principal.tenant_id)
    # Partner tenants (TEMPA-168): tempa-web shows /partner in a partner, and who manages a client.
    row = session.execute(
        select(Tenant.kind, Tenant.partner_id).where(Tenant.id == principal.tenant_id)
    ).one_or_none()
    return {
        "tenant_kind": (row.kind if row else None) or "standard",
        "tenant_partner": row.partner_id if row else None,
        "user_id": str(principal.user_id),
        "email": principal.email,
        "name": principal.name,
        "tenant": principal.tenant_id,
        # None for a login whose directory has no tenant of its own (TEMPA-113).
        "signin_tenant": principal.signin_tenant,
        "default_node": principal.default_node,
        "roles": [{"node": b.path[-1], "path": ".".join(b.path), "role": b.role} for b in principal.bindings],
        # One of the installation's operators (TEMPA-055): tempa-web shows the operator console (TEMPA-057).
        "operator": principal.operator,
        # Why one of the operators is none for this sign-in (TEMPA-173: no proven MFA), else None.
        "operator_refused": principal.operator_refused,
        # How this request's login signed in, and how long a web sign-in into this tenant lasts (TEMPA-067):
        # tempa-web ends its session cookie then.
        "login": {"provider": principal.login_provider, "mfa": principal.login_mfa},
        "session_hours": effective.session_hours,
        # One tenant or many (TEMPA-322): a single-tenant installation has no partner or tenant switching in
        # tempa-web. `dedicated` is the older name of `single` (TEMPA-059).
        "mode": mode(settings),
        "dedicated": pinned_tenant(settings) is not None,
        # The edition, modules and features, as discovery reports them (TEMPA-320).
        **installed().edition_json(settings.version),
        # The modules' menu items this person sees (TEMPA-319): tempa-web adds them to the core menu.
        "menu": installed().menu_json({b.role for b in principal.bindings}),
    }


@router.get("/me/tenants")
def my_tenants(principal: PrincipalDep, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """The tenants the signed-in person belongs to (TEMPA-066): every tenant their account has a user in, with
    the roles they hold there. `current` is the tenant this request works in, `signin` the one their login
    belongs to; any other is reached with `X-Tempa-Tenant` (tempa-web, MCP) or `tempa login --tenant`. A
    dedicated installation (TEMPA-059) lists its pinned tenant only."""
    found = tenants_of(session, principal.account_id) if principal.account_id is not None else []
    found = [t for t in found if outside_pin(settings, t.tenant_id) is None]
    if not any(t.tenant_id == principal.tenant_id for t in found):
        # A user from before accounts: it knows its own tenant only.
        roles = tuple(sorted({b.role for b in principal.bindings}))
        found.append(TenantMembership(tenant_id=principal.tenant_id, name=principal.tenant_id, roles=roles))
    signin = principal.signin_tenant  # None: the login has no tenant of its own (TEMPA-113)
    return {
        "current": principal.tenant_id,
        "signin": signin,
        "tenants": [
            {
                "id": t.tenant_id,
                "name": t.name,
                "roles": list(t.roles),
                "current": t.tenant_id == principal.tenant_id,
                "signin": t.tenant_id == signin,
                "status": t.status,
            }
            for t in sorted(found, key=lambda t: t.tenant_id)
        ],
    }


@router.get("/repos/resolve", dependencies=[Depends(rate_limited("profile"))])
def resolve_repo(
    principal: PrincipalDep,
    session: SessionDep,
    remote: Annotated[
        str, Query(min_length=1, max_length=2048, description="a git remote, raw or normalised")
    ],
) -> dict[str, Any]:
    """Whether a repo is registered in the caller's tenant (TEMPA-066): the CLI asks each tenant it is logged
    in to, to pick the tenant a repo belongs to. Says nothing about any other tenant. A repo of a node the
    caller may neither see nor get the profile of (TEMPA-215) answers exactly like an unregistered one, so the
    endpoint is no map of the other teams' repos; counted against the profile limits. `strict_repos` is the
    tenant's strict mode (TEMPA-290): the CLI then asks for the root rule (`X-Tempa-Root-Only`) for a repo
    none of the person's tenants registered (or several did, unchosen)."""
    normalized = normalize_remote(remote)
    node: Node | None = None
    if normalized is not None:
        node = session.scalar(
            select(Node)
            .join(Repo, Repo.node_id == Node.id)
            .where(Repo.tenant_id == principal.tenant_id, Repo.normalized_remote == normalized)
        )
    shown = node.key if node is not None and _may_see_repo_node(session, principal, node) else None
    return {
        "tenant": principal.tenant_id,
        "repo": normalized,
        "registered": shown is not None,
        "node": shown,
        "strict_repos": tenant_settings.strict_repos_of(session, principal.tenant_id),
    }


def _may_see_repo_node(session: Session, principal: Principal, node: Node) -> bool:
    path = node_paths(session, principal.tenant_id).get(node.id)
    if path is not None and principal.can(Permission.TREE_READ, path):
        return True
    model = _live_config(session, principal.tenant_id)
    if model is None or principal.via == "config_token":
        return False
    return may_serve_node(session, principal, model, node.key)


def _live_config(session: Session, tenant_id: str) -> ConfigModel | None:
    live = live_model(session, tenant_id)
    return live[1] if live else None


def _node_json(
    node: Node, path: tuple[str, ...], repos: list[str], model: ConfigModel | None
) -> dict[str, Any]:
    """`source` is the node's file in the config repo (tenant.yaml or nodes/.../node.yaml), for links."""
    source = model.nodes[node.key].source if model and node.key in model.nodes else None
    return {
        "id": node.key,
        "kind": node.kind,
        "name": node.name,
        "parent": path[-2] if len(path) > 1 else None,
        "path": ".".join(path),
        "repos": repos,
        "source": source,
    }


def tree_json(
    session: Session, tenant_id: str, visible: Callable[[tuple[str, ...]], bool] = lambda _: True
) -> list[dict[str, Any]]:
    """The tenant's nodes whose path is `visible`, parents before children, with repos and source files."""
    paths = node_paths(session, tenant_id)
    nodes = session.scalars(select(Node).where(Node.tenant_id == tenant_id)).all()
    repos: dict[Any, list[str]] = {}
    for repo in session.scalars(select(Repo).where(Repo.tenant_id == tenant_id)):
        repos.setdefault(repo.node_id, []).append(repo.normalized_remote)
    shown = sorted((n for n in nodes if visible(paths[n.id])), key=lambda n: paths[n.id])
    model = _live_config(session, tenant_id)
    return [_node_json(n, paths[n.id], sorted(repos.get(n.id, [])), model) for n in shown]


@router.get("/nodes")
def list_nodes(
    principal: TreeReader,
    session: SessionDep,
    settings: SettingsDep,
    counts: Annotated[
        bool, Query(description="add people, devices and the enrolled share per node (TEMPA-273)")
    ] = False,
) -> dict[str, Any]:
    """Every node in the caller's visible subtrees, parents before children, with repos. With `counts`, each
    node has `counts` (everyone whose default team is in its subtree: people, their devices, the enrolled ones
    and the share) where the caller may read KPIs, else null."""
    scopes = principal.scopes(Permission.TREE_READ)
    nodes = tree_json(session, principal.tenant_id, lambda path: any(is_within(path, s) for s in scopes))
    if counts:
        found = node_counts(
            session, principal.tenant_id, settings.device_stale_after_seconds, datetime.now(UTC)
        )
        for node in nodes:
            path = tuple(node["path"].split("."))
            node["counts"] = (
                found.get(path, EMPTY_COUNTS) if principal.can(Permission.KPI_READ, path) else None
            )
    return {"scopes": [".".join(s) for s in scopes], "nodes": nodes}


EMPTY_COUNTS: dict[str, int | float | None] = {
    "people": 0,
    "devices": 0,
    "enrolled": 0,
    "enrolment_rate": None,
}


@router.get("/nodes/{node_id}")
def get_node(node_id: str, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    node = session.scalar(select(Node).where(Node.tenant_id == principal.tenant_id, Node.key == node_id))
    if node is None:
        raise HTTPException(404, "no such node")
    path = node_paths(session, principal.tenant_id)[node.id]
    check(principal, Permission.TREE_READ, path)
    repos = sorted(session.scalars(select(Repo.normalized_remote).where(Repo.node_id == node.id)))
    return _node_json(node, path, repos, _live_config(session, principal.tenant_id))
