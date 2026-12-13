"""The Context page (gap audit 5.4, step 8): the tenant's MCP endpoints in the live config and, per node,
which of them and which of their tools its developers get, resolved as the node's effective profile is (a
staged rollout, a kill switch and the kill list included). Read-only: an endpoint changes in a config draft.

The per-person sign-ins stay counts (`mcp_sign_in.counts`, platform owners); nothing here names anyone.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.profile import KilledAsset, UserContext
from tempa_api.schema.profile import Profile as ProfileModel
from tempa_api.services import rollout_state, tenant_settings
from tempa_api.services.config import live_model
from tempa_api.services.profiles import killed_assets, resolve_picked
from tempa_config.model import PACKS_DIR, ConfigModel, McpDef, NodeDef


def pack_of(source: str) -> str | None:
    """The library pack an asset came with (`packs/<id>/...`), or None for the config's own."""
    parts = source.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == PACKS_DIR else None


def endpoint_json(
    endpoint: McpDef, urls: Mapping[str, str], killed: frozenset[KilledAsset]
) -> dict[str, Any]:
    """One endpoint of the config: its url as developers get it (the tenant's `mcp_urls` first), how the
    proxy signs in, the tool allowlist (null: every tool), its file, its pack and whether the kill list
    withdrew it."""
    return {
        "name": endpoint.name,
        "description": endpoint.description,
        "url": urls.get(endpoint.name, endpoint.url),
        "auth": endpoint.auth,
        "scope": endpoint.scope,
        "tools": endpoint.tools,
        "source": endpoint.source,
        "pack": pack_of(endpoint.source),
        "withdrawn": KilledAsset("mcp", endpoint.name) in killed,
    }


def endpoints_json(
    model: ConfigModel, urls: Mapping[str, str], killed: frozenset[KilledAsset]
) -> list[dict[str, Any]]:
    """Every MCP endpoint the config defines, by name."""
    return [endpoint_json(model.mcp[name], urls, killed) for name in sorted(model.mcp)]


def node_json(node: NodeDef, via: str, profile: ProfileModel) -> dict[str, Any]:
    """A node with the endpoints its effective profile carries, each with its tools and the level that set it.
    `via` says where the profile comes from: a `minimal` kill switch serves no endpoint at all."""
    return {
        "node": node.id,
        "name": node.name,
        "kind": node.kind,
        "path": node.dotted_path,
        "repos": list(node.repos),
        "via": via,
        "endpoints": [
            {"name": e.name, "auth": e.auth, "tools": e.tools, "from": e.why.node} for e in profile.mcp
        ],
    }


def context(
    session: Session, settings: Settings, tenant_id: str, visible: Callable[[list[str]], bool]
) -> dict[str, Any]:
    """The live version's endpoints and every node of the live tree whose path `visible` accepts, parents
    first. No live version: no endpoints and no nodes. `strict_repos` (TEMPA-290): a repo no node registered
    gets no MCP endpoint at all."""
    strict = tenant_settings.strict_repos_of(session, tenant_id)
    live = live_model(session, tenant_id)
    if live is None:
        return {"version": None, "strict_repos": strict, "endpoints": [], "nodes": []}
    version, model = live
    urls = tenant_settings.load(session, settings, tenant_id).mcp_urls
    killed = killed_assets(session, tenant_id)
    state = rollout_state.load(session, tenant_id)
    now = datetime.now(UTC)
    nodes = []
    for node in model.nodes.values():
        if not visible(node.path):
            continue
        picked = rollout_state.pick(state, live, node.id)
        profile = resolve_picked(picked, node.id, user=UserContext(), repo=None, now=now, killed=killed)
        nodes.append(node_json(node, picked.via, profile))
    return {
        "version": version.source_ref,
        "strict_repos": strict,
        "endpoints": endpoints_json(model, urls, killed),
        "nodes": nodes,
    }
