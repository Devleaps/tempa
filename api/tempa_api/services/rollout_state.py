"""Which config a node gets (TEMPA-091): the live version, a staged rollout's version on its canary nodes, or
what a kill switch falls back to.

Read-only: `load` reads the tenant's active rollout and engaged kill switches once per request, `pick` decides
for one node with no I/O. The changes (stage, promote, abort, engage, release) are in `services/rollouts.py`.

- A **staged rollout** gives its version to the canary nodes and everything below them; every other node keeps
  the live version.
- A **kill switch** on the tenant or on a node (and its subtree) beats both: `last_good` serves the version
  it falls back to, `minimal` the safe minimal profile (`profile.resolver.minimal`). When several switches
  cover a node the strictest wins: `minimal` before `last_good`, then the one nearest the tenant.
"""

from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import ConfigKillSwitch, ConfigRollout, ConfigVersion
from tempa_api.services.config import model_of
from tempa_config.model import ConfigModel

Via = Literal["live", "canary", "last_good", "minimal"]

MINIMAL_LABEL = "kill-switch:"
"""How the minimal profile's `version` starts: `kill-switch:<id>`."""


@dataclass(frozen=True)
class State:
    rollout: ConfigRollout | None = None
    candidate: tuple[ConfigVersion, ConfigModel] | None = None
    """The rollout's staged version and its model."""
    switches: tuple[ConfigKillSwitch, ...] = ()
    """The engaged kill switches."""
    fallbacks: dict[str, tuple[ConfigVersion, ConfigModel]] = field(default_factory=dict)
    """Per `last_good` switch id, the version it serves."""

    def is_canary(self, path: list[str]) -> bool:
        return self.rollout is not None and any(node in self.rollout.nodes for node in path)

    def switch_for(self, path: list[str]) -> ConfigKillSwitch | None:
        """The engaged switch that covers a node with this path (tenant id first), the strictest first."""
        covering = [s for s in self.switches if s.node is None or s.node in path]
        if not covering:
            return None

        def rank(switch: ConfigKillSwitch) -> tuple[int, int]:
            depth = -1 if switch.node is None else path.index(switch.node)
            return (0 if switch.mode == "minimal" else 1, depth)

        return min(covering, key=rank)


@dataclass(frozen=True)
class Pick:
    """What one node gets."""

    version: ConfigVersion
    """The version its profile is resolved from (for `minimal`: the one it would get without the switch)."""
    model: ConfigModel
    via: Via
    switch: ConfigKillSwitch | None = None

    @property
    def label(self) -> str:
        """The profile's `version`: the version's ref, or `kill-switch:<id>` for the minimal profile."""
        if self.via == "minimal" and self.switch is not None:
            return f"{MINIMAL_LABEL}{self.switch.id}"
        return self.version.source_ref

    @property
    def cacheable(self) -> bool:
        """Profiles from the live or the staged version are cached; a kill switch's never are."""
        return self.via in ("live", "canary")


def load(session: Session, tenant_id: str) -> State:
    rollout = session.scalar(
        select(ConfigRollout).where(ConfigRollout.tenant_id == tenant_id, ConfigRollout.status == "active")
    )
    candidate = None
    if rollout is not None:
        version = session.get(ConfigVersion, rollout.version_id)
        if version is not None and version.snapshot is not None:
            candidate = (version, model_of(version))
    switches = tuple(
        session.scalars(
            select(ConfigKillSwitch)
            .where(ConfigKillSwitch.tenant_id == tenant_id, ConfigKillSwitch.released_at.is_(None))
            .order_by(ConfigKillSwitch.created_at)
        )
    )
    fallbacks: dict[str, tuple[ConfigVersion, ConfigModel]] = {}
    for switch in switches:
        if switch.mode == "last_good" and switch.fallback_version_id is not None:
            fallback = session.get(ConfigVersion, switch.fallback_version_id)
            if fallback is not None and fallback.snapshot is not None:
                fallbacks[str(switch.id)] = (fallback, model_of(fallback))
    return State(rollout if candidate else None, candidate, switches, fallbacks)


def pick(state: State, live: tuple[ConfigVersion, ConfigModel], node_id: str) -> Pick:
    """What the node `node_id` of the live tree gets. A canary node the staged version does not have keeps the
    live one; a `last_good` switch whose version is gone serves the minimal profile (never nothing)."""
    version, model = live
    path = model.nodes[node_id].path
    via: Via = "live"
    if state.candidate is not None and state.is_canary(path) and node_id in state.candidate[1].nodes:
        (version, model), via = state.candidate, "canary"
    switch = state.switch_for(path)
    if switch is None:
        return Pick(version, model, via)
    fallback = state.fallbacks.get(str(switch.id))
    if switch.mode == "last_good" and fallback is not None:
        return Pick(fallback[0], fallback[1], "last_good", switch)
    return Pick(version, model, "minimal", switch)
