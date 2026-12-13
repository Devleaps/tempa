"""Staged rollouts and kill switches (TEMPA-091): the changes. What a node gets is in
`services/rollout_state.py`.

- **Stage**: a draft published with canary nodes becomes a `valid` version (not live) and an `active` rollout:
  the canary nodes and their subtrees get it at their next sync, everyone else keeps live. One active rollout
  per tenant; publishing another draft waits for it (409, action `rollout`).
- **Promote** makes the staged version live for everyone (audited `config.publish` with `details.rollout`);
  **abort** ends the rollout, the canary nodes go back to live (`config.rollout_abort`). Another version going
  live (a push, a rollback) ends it too (`publish._end_superseded_rollout`).
- **Kill switch** on the tenant or a node: `last_good` serves a published version (by default the one that was
  live before the current one), `minimal` the safe minimal profile. Engaged and released by people with
  `config.kill_switch` on that node; audited `kill_switch.engage` and `kill_switch.release`.

Cached profiles are forgotten on every change, so the next sync of every developer sees it. Profiles stay
signed whatever serves them (`profiles.serve_profile`).
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.principal import Path
from tempa_api.db.models import ConfigKillSwitch, ConfigRollout, ConfigVersion, Tenant
from tempa_api.services import publish, rollout_state
from tempa_api.services.config import live_model, live_version, model_of
from tempa_api.services.profiles import forget_profiles
from tempa_config.model import ConfigModel

MAX_CANARY_NODES = 20
MAX_REASON = 500
Mode = Literal["last_good", "minimal"]


class RolloutError(Exception):
    """A rollout or kill switch request that cannot be done: answered `{"detail", ...extra}` with its status
    (`rollout_error`, registered in main.py)."""

    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


def _now() -> datetime:
    return datetime.now(UTC)


def active(session: Session, tenant_id: str, *, lock: bool = False) -> ConfigRollout | None:
    query = select(ConfigRollout).where(
        ConfigRollout.tenant_id == tenant_id, ConfigRollout.status == "active"
    )
    return session.scalar(query.with_for_update() if lock else query)


def forget(session: Session, tenant_id: str) -> None:
    """Every cached profile of the tenant: the next sync resolves again with the new state."""
    forget_profiles(session, tenant_id=tenant_id)


# --- staged rollouts ----------------------------------------------------------------------------------------


def check_canary(model: ConfigModel, nodes: Sequence[str]) -> list[str]:
    """The canary node ids, deduplicated in order: each a node of `model` other than the tenant (a rollout to
    the tenant is a publish). 422 otherwise."""
    chosen = list(dict.fromkeys(n.strip() for n in nodes if n.strip()))
    if not chosen:
        raise RolloutError(422, "name at least one canary node, or publish to everyone")
    if len(chosen) > MAX_CANARY_NODES:
        raise RolloutError(422, f"at most {MAX_CANARY_NODES} canary nodes")
    unknown = [n for n in chosen if n not in model.nodes]
    if unknown:
        raise RolloutError(422, f"no such node in the draft: {', '.join(unknown)}")
    if model.tenant.id in chosen:
        raise RolloutError(422, "the tenant is every node: publish without canary nodes instead")
    return chosen


def start(
    session: Session,
    tenant_id: str,
    version: ConfigVersion,
    nodes: Sequence[str],
    actor: str,
    details: Mapping[str, Any],
) -> ConfigRollout:
    """The rollout of a version `publish_bundle(live=False)` just staged (same transaction): audited
    `config.stage`, cached profiles forgotten, committed."""
    rollout = ConfigRollout(
        tenant_id=tenant_id,
        version_id=version.id,
        base_version_id=session.scalar(select(Tenant.live_config_version_id).where(Tenant.id == tenant_id)),
        nodes=list(nodes),
        status="active",
        created_by=actor,
    )
    session.add(rollout)
    session.flush()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_STAGE,
        target=version.source_ref,
        details=dict(details)
        | {"rollout": str(rollout.id), "nodes": list(nodes), "version": str(version.id)},
    )
    forget(session, tenant_id)
    session.commit()
    return rollout


def _active_or_404(session: Session, tenant_id: str) -> ConfigRollout:
    rollout = active(session, tenant_id, lock=True)
    if rollout is None:
        raise RolloutError(404, "no staged rollout is active")
    return rollout


def promote(session: Session, tenant_id: str, actor: str) -> tuple[ConfigRollout, ConfigVersion]:
    """The staged version becomes live for everyone: audited `config.publish` (with `details.rollout`)."""
    session.execute(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update())
    rollout = _active_or_404(session, tenant_id)
    version = session.get(ConfigVersion, rollout.version_id)
    assert version is not None
    previous = publish.make_live(session, version, model_of(version), actor)
    rollout.status = "promoted"
    rollout.ended_at = _now()
    rollout.ended_by = actor
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_PUBLISH,
        target=version.source_ref,
        details={
            "source": version.source,
            "bundle": version.bundle_id,
            "rollout": str(rollout.id),
            "nodes": list(rollout.nodes),
            "previous": previous.source_ref if previous else None,
        },
    )
    forget(session, tenant_id)
    session.commit()
    return rollout, version


def abort(session: Session, tenant_id: str, actor: str, reason: str | None) -> ConfigRollout:
    """End the rollout without promoting it: the canary nodes get the live version again."""
    rollout = _active_or_404(session, tenant_id)
    rollout.status = "aborted"
    rollout.ended_at = _now()
    rollout.ended_by = actor
    rollout.end_reason = (reason or "").strip()[:MAX_REASON] or None
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_ROLLOUT_ABORT,
        target=str(rollout.id),
        details={"reason": rollout.end_reason, "nodes": list(rollout.nodes)},
    )
    forget(session, tenant_id)
    session.commit()
    return rollout


# --- kill switches ------------------------------------------------------------------------------------------


def last_good(session: Session, tenant_id: str) -> ConfigVersion | None:
    """The version that was live before the current one: the newest other published version."""
    live = live_version(session, tenant_id)
    query = select(ConfigVersion).where(
        ConfigVersion.tenant_id == tenant_id,
        ConfigVersion.status == "superseded",
        ConfigVersion.published_at.is_not(None),
        ConfigVersion.snapshot.is_not(None),
    )
    if live is not None:
        query = query.where(ConfigVersion.id != live.id)
    return session.scalar(query.order_by(ConfigVersion.published_at.desc()).limit(1))


def engaged(session: Session, tenant_id: str, node: str | None) -> ConfigKillSwitch | None:
    query = select(ConfigKillSwitch).where(
        ConfigKillSwitch.tenant_id == tenant_id, ConfigKillSwitch.released_at.is_(None)
    )
    query = query.where(ConfigKillSwitch.node.is_(None) if node is None else ConfigKillSwitch.node == node)
    return session.scalar(query.with_for_update())


def engage(
    session: Session,
    tenant_id: str,
    *,
    node: str | None,
    path: Path,
    mode: Mode,
    fallback: ConfigVersion | None,
    reason: str,
    actor: str,
) -> ConfigKillSwitch:
    """Engage the switch of the tenant (`node` None) or a node. `last_good` needs a published version (the
    caller's choice, else the one live before the current one; 409 when there is none: use `minimal`). 409
    when that switch is engaged already."""
    if engaged(session, tenant_id, node) is not None:
        raise RolloutError(
            409, f"the kill switch of {node or 'the tenant'} is engaged already: release it first"
        )
    if mode == "last_good":
        fallback = fallback or last_good(session, tenant_id)
        if fallback is None:
            raise RolloutError(
                409, "there is no earlier published version to fall back to: engage the minimal profile"
            )
        if fallback.status not in ("live", "superseded") or fallback.snapshot is None:
            raise RolloutError(409, f"config version {fallback.source_ref} was never published")
    else:
        fallback = None
    switch = ConfigKillSwitch(
        tenant_id=tenant_id,
        node=node,
        mode=mode,
        fallback_version_id=fallback.id if fallback is not None else None,
        reason=reason.strip()[:MAX_REASON],
        created_by=actor,
    )
    session.add(switch)
    session.flush()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.KILL_SWITCH_ENGAGE,
        target=node or tenant_id,
        node=path,
        details={
            "switch": str(switch.id),
            "mode": mode,
            "fallback": fallback.source_ref if fallback is not None else None,
            "reason": switch.reason,
        },
    )
    forget(session, tenant_id)
    session.commit()
    return switch


def release(session: Session, tenant_id: str, node: str | None, path: Path, actor: str) -> ConfigKillSwitch:
    switch = engaged(session, tenant_id, node)
    if switch is None:
        raise RolloutError(404, f"the kill switch of {node or 'the tenant'} is not engaged")
    switch.released_at = _now()
    switch.released_by = actor
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.KILL_SWITCH_RELEASE,
        target=node or tenant_id,
        node=path,
        details={"switch": str(switch.id), "mode": switch.mode},
    )
    forget(session, tenant_id)
    session.commit()
    return switch


# --- the overview -------------------------------------------------------------------------------------------


def version_json(version: ConfigVersion | None) -> dict[str, Any] | None:
    if version is None:
        return None
    return {
        "id": str(version.id),
        "ref": version.source_ref,
        "source": version.source,
        "status": version.status,
    }


def rollout_json(session: Session, rollout: ConfigRollout | None) -> dict[str, Any] | None:
    if rollout is None:
        return None
    return {
        "id": str(rollout.id),
        "status": rollout.status,
        "version": version_json(session.get(ConfigVersion, rollout.version_id)),
        "base": version_json(
            session.get(ConfigVersion, rollout.base_version_id) if rollout.base_version_id else None
        ),
        "nodes": list(rollout.nodes),
        "created_by": rollout.created_by,
        "created_at": rollout.created_at.isoformat() if rollout.created_at else None,
        "ended_at": rollout.ended_at.isoformat() if rollout.ended_at else None,
        "ended_by": rollout.ended_by,
        "end_reason": rollout.end_reason,
    }


def switch_json(session: Session, switch: ConfigKillSwitch) -> dict[str, Any]:
    fallback = session.get(ConfigVersion, switch.fallback_version_id) if switch.fallback_version_id else None
    return {
        "id": str(switch.id),
        "node": switch.node,
        "mode": switch.mode,
        "fallback": version_json(fallback),
        "reason": switch.reason,
        "created_by": switch.created_by,
        "created_at": switch.created_at.isoformat() if switch.created_at else None,
        "released_at": switch.released_at.isoformat() if switch.released_at else None,
        "released_by": switch.released_by,
    }


def overview(
    session: Session, tenant_id: str, visible: Callable[[list[str]], bool] | None = None
) -> dict[str, Any]:
    """The live version, the active rollout, the engaged kill switches, the last rollouts, and per node of the
    live tree (only those whose path `visible` accepts) which version it gets and why."""
    live = live_model(session, tenant_id)
    state = rollout_state.load(session, tenant_id)
    nodes: list[dict[str, Any]] = []
    if live is not None:
        for node in live[1].nodes.values():
            if visible is not None and not visible(node.path):
                continue
            picked = rollout_state.pick(state, live, node.id)
            nodes.append(
                {
                    "node": node.id,
                    "name": node.name,
                    "kind": node.kind,
                    "path": node.dotted_path,
                    "via": picked.via,
                    "version": picked.label,
                    "version_id": str(picked.version.id) if picked.via != "minimal" else None,
                    "switch": str(picked.switch.id) if picked.switch is not None else None,
                }
            )
    recent = session.scalars(
        select(ConfigRollout)
        .where(ConfigRollout.tenant_id == tenant_id)
        .order_by(ConfigRollout.created_at.desc())
        .limit(10)
    )
    return {
        "live": version_json(live[0]) if live is not None else None,
        "rollout": rollout_json(session, state.rollout),
        "kill_switches": [switch_json(session, s) for s in state.switches],
        "last_good": version_json(last_good(session, tenant_id)),
        "nodes": nodes,
        "recent": [rollout_json(session, r) for r in recent],
    }
