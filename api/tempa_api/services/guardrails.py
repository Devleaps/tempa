"""The Guardrails page (gap audit 5.4 step 7): what guards a developer's tool calls, in one read.

Per node of the caller's part of the tree: the policy bundles in force with their lock and the level (or
library pack) they come from, the decision when no policy matches, the fail mode (TEMPA-294), the policy
exceptions in force and whether a staged rollout or a kill switch serves the node (TEMPA-091). Next to it the
engaged kill switches that cover one of those nodes, the kill list, and how each harness carries a deny, an
ask and a lock. Each node is resolved as the effective-profile view resolves it, so the page and the node's
profile never disagree. Read-only.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.coverage import guardrail_coverage
from tempa_api.db.models import KillListEntry
from tempa_api.profile import UserContext
from tempa_api.schema.profile import Profile
from tempa_api.services import rollout_state, rollouts
from tempa_api.services.config import live_model
from tempa_api.services.profiles import killed_assets, resolve_picked
from tempa_config.model import ConfigModel

PACK_PREFIX = "packs/"


def overview(
    session: Session, tenant_id: str, now: datetime, visible: Callable[[list[str]], bool]
) -> dict[str, Any]:
    """The live version, the nodes whose path `visible` accepts with their guardrails, the engaged kill
    switches that cover one of them, the kill list and the harnesses."""
    live = live_model(session, tenant_id)
    state = rollout_state.load(session, tenant_id)
    killed = killed_assets(session, tenant_id)
    nodes: list[dict[str, Any]] = []
    paths: list[list[str]] = []
    if live is not None:
        for node in live[1].nodes.values():
            if not visible(node.path):
                continue
            picked = rollout_state.pick(state, live, node.id)
            profile = resolve_picked(picked, node.id, user=UserContext(), repo=None, now=now, killed=killed)
            nodes.append(
                {
                    "node": node.id,
                    "name": node.name,
                    "kind": node.kind,
                    "path": node.dotted_path,
                    "via": picked.via,
                    "version": picked.label,
                }
                | node_guardrails(profile, picked.model)
            )
            paths.append(node.path)
    switches = [s for s in state.switches if any(s.node is None or s.node in p for p in paths)]
    return {
        "live": rollouts.version_json(live[0]) if live is not None else None,
        "nodes": nodes,
        "kill_switches": [rollouts.switch_json(session, s) for s in switches],
        "kill_list": kill_list(session, tenant_id),
        "harnesses": guardrail_coverage(),
    }


def node_guardrails(profile: Profile, model: ConfigModel) -> dict[str, Any]:
    """A node's guardrails from its effective profile: bundles with lock and source, the decision when no
    policy matches, the fail mode and the number of policy exceptions."""
    setting = profile.settings.get("fail_mode")
    return {
        "policies": [
            {
                "name": b.name,
                "set_at": b.why.node,
                "mode": b.why.mode,
                "pack": pack_of(model, b.name),
            }
            for b in profile.policies.bundles
        ],
        "default_decision": profile.policies.default_decision,
        "fail_mode": (
            {"value": setting.value, "set_at": setting.why.node, "mode": setting.why.mode}
            if setting is not None
            else {"value": "ask", "set_at": None, "mode": None}
        ),
        "exceptions": len(profile.policies.exceptions or []),
    }


def pack_of(model: ConfigModel, bundle: str) -> str | None:
    """The library pack a bundle comes from (`packs/<pack>/policies/<name>`), or None for the config's own."""
    found = model.policies.get(bundle)
    if found is None or not found.source.startswith(PACK_PREFIX):
        return None
    return found.source.removeprefix(PACK_PREFIX).split("/", 1)[0]


def kill_list(session: Session, tenant_id: str) -> list[dict[str, Any]]:
    """Assets withdrawn from every profile, the oldest first (`GET /v1/kill-list` too)."""
    rows = session.scalars(
        select(KillListEntry).where(KillListEntry.tenant_id == tenant_id).order_by(KillListEntry.created_at)
    )
    return [entry_json(e) for e in rows]


def entry_json(entry: KillListEntry) -> dict[str, Any]:
    return {
        "kind": entry.asset_kind,
        "name": entry.asset_name,
        "reason": entry.reason,
        "by": entry.created_by,
        "at": entry.created_at.isoformat(),
    }
