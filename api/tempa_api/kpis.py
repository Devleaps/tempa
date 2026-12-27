"""The MVP KPIs, aggregated per team and always limited to the viewer's part of the tree.

Enrolment and account kinds come from Postgres (devices and heartbeats; their SQL is versioned in
`api/kpis/`), active use, policy decisions and the use per harness from the telemetry store
(`tempa_api.telemetry_store`). The viewer's subtree is always added as a filter, and team is the lowest
grain: no query here returns individual developers.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path as FsPath
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Path, is_within
from tempa_api.config import Settings
from tempa_api.coverage import load_matrices
from tempa_api.db.models import Device, User
from tempa_api.services.devices import group_logins
from tempa_api.services.tree import ltree_path
from tempa_api.telemetry_store import StoreUnavailable, TelemetryStore

log = logging.getLogger(__name__)
KPI_DIR = FsPath(__file__).resolve().parents[1] / "kpis"
_HEADER = re.compile(r"^-- (\w+): (.+)$", re.M)

TELEMETRY = "telemetry"
"""The engine of the KPIs the telemetry store answers."""
TELEMETRY_KPIS = {
    "active_use": "Active use",
    "harness_use": "Use per harness",
    "policy_decisions": "Policy decisions by policy",
}
"""The telemetry KPIs and their titles; the store has one method each."""


@dataclass(frozen=True)
class KpiDef:
    name: str
    title: str
    engine: str
    sql: str
    """The Postgres SQL; empty for a telemetry KPI."""


@cache
def kpi_defs() -> dict[str, KpiDef]:
    defs = {name: KpiDef(name, title, TELEMETRY, "") for name, title in TELEMETRY_KPIS.items()}
    for path in sorted(KPI_DIR.glob("*.sql")):
        sql = path.read_text()
        header = dict(_HEADER.findall(sql))
        defs[header["kpi"]] = KpiDef(header["kpi"], header["title"], header["engine"], sql)
    return dict(sorted(defs.items()))


STORE_UNAVAILABLE = "the telemetry store is unavailable; try again later"
STORE_NOT_CONFIGURED = "no telemetry store is configured (TEMPA_TELEMETRY_STORE)"


def store_unavailable(exc: StoreUnavailable, tenant: str) -> HTTPException:
    """The 503 for a store that did not answer: a generic text for the caller (the store's error can name an
    internal address, TEMPA-232); what failed goes to the log."""
    log.warning("telemetry store query failed for tenant %s: %s (status %s)", tenant, exc, exc.status)
    return HTTPException(503, STORE_UNAVAILABLE)


TELEMETRY_ELSEWHERE = (
    "telemetry is sent to your own OTEL product: this installation keeps no telemetry in Tempa "
    "(TEMPA_TELEMETRY_STORE=none), so this has nothing to show here"
)
"""The answer of a telemetry screen on an installation that only forwards telemetry (TEMPA-330). tempa-web
recognises it by its start (`ApiError.telemetryElsewhere`)."""


def require_store(store: TelemetryStore | None, settings: Settings) -> TelemetryStore:
    """The store; else a 409 when the installation sends its telemetry elsewhere on purpose
    (`TEMPA_TELEMETRY_STORE=none`), a 503 when it has no store configured."""
    if store is None:
        if settings.telemetry_store_kind == "none":
            raise HTTPException(409, TELEMETRY_ELSEWHERE)
        raise HTTPException(503, STORE_NOT_CONFIGURED)
    return store


class OutOfScope(Exception):
    pass


def kpi_scopes(viewer: Sequence[Path], requested: Path) -> list[Path]:
    """The subtrees a KPI covers: the requested node when the viewer may see it, otherwise the viewer's own
    subtrees inside it. Never anything outside the viewer's scopes."""
    if any(is_within(requested, scope) for scope in viewer):
        return [requested]
    inside = [scope for scope in viewer if is_within(scope, requested)]
    if not inside:
        raise OutOfScope("outside your part of the tree")
    return inside


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def enrolment(
    session: Session,
    settings: Settings,
    tenant: str,
    scopes: Sequence[Path],
    live_version: str | None,
    now: datetime,
) -> list[dict[str, Any]]:
    rows = session.execute(
        text(kpi_defs()["enrolment"].sql),
        {
            "tenant": tenant,
            "paths": [ltree_path(s) for s in scopes],
            "since": now - timedelta(seconds=settings.device_stale_after_seconds),
            "live_version": live_version or "",
        },
    ).mappings()
    return [
        {
            "team": r["team"],
            "developers": r["developers"],
            "enrolled": r["enrolled"],
            "in_sync": r["in_sync"],
            "enrolment_rate": _rate(r["enrolled"], r["developers"]),
            "compliance_rate": _rate(r["in_sync"], r["enrolled"]),
        }
        for r in rows
    ]


def account_kinds(
    session: Session, settings: Settings, tenant: str, scopes: Sequence[Path], now: datetime
) -> list[dict[str, Any]]:
    """Enrolled devices per team and Claude account kind, with the attested ones (TEMPA-132). A device counts
    once, by its last seen login (`services/devices.py`)."""
    logins = session.scalars(
        select(Device)
        .join(User, User.id == Device.user_id)
        .where(User.tenant_id == tenant, Device.revoked_at.is_(None))
    )
    rows = session.execute(
        text(kpi_defs()["account_kinds"].sql),
        {
            "devices": [str(device.current.id) for device in group_logins(logins)],
            "tenant": tenant,
            "paths": [ltree_path(s) for s in scopes],
            "since": now - timedelta(seconds=settings.device_stale_after_seconds),
        },
    ).mappings()
    return [
        {
            "team": r["team"],
            "account_kind": r["account_kind"],
            "devices": int(r["devices"]),
            "attested": int(r["attested"]),
        }
        for r in rows
    ]


def active_use(
    store: TelemetryStore,
    developers: dict[str, int],
    tenant: str,
    scopes: Sequence[Path],
    start: datetime,
    end: datetime,
    harness: str | None = None,
) -> list[dict[str, Any]]:
    rows = store.active_use(tenant, scopes, start, end, harness)
    return [
        {
            "team": r["team"],
            "week": r["week"],
            "active_developers": r["active_developers"],
            "developers": developers.get(r["team"], 0),
            "active_rate": _rate(r["active_developers"], developers.get(r["team"], 0)),
            "sessions": r["sessions"],
        }
        for r in rows
    ]


def policy_decisions(
    store: TelemetryStore,
    tenant: str,
    scopes: Sequence[Path],
    start: datetime,
    end: datetime,
    harness: str | None = None,
) -> list[dict[str, Any]]:
    rows = store.policy_decisions(tenant, scopes, start, end, harness)
    return [
        {
            "team": r["team"],
            "policy": r["policy_id"],
            "decision": r["decision"],
            "decisions": r["decisions"],
        }
        for r in rows
    ]


def reports_cost(harness: str) -> bool:
    """Whether a harness reports a cost in USD: only where its telemetry capability is native (TEMPA-136)."""
    known = {h.id: h for h in load_matrices().harnesses}
    return harness in known and known[harness].capabilities["telemetry"].level == "native"


def reports_tokens(harness: str) -> bool:
    """Whether a harness reports tokens: not where Tempa's hook is its only telemetry (`telemetry-from-hook`,
    Antigravity, TEMPA-182), whose hooks carry none. An unknown harness may have reported some."""
    known = {h.id: h for h in load_matrices().harnesses}
    return harness not in known or known[harness].capabilities["telemetry"].rule != "telemetry-from-hook"


AI_UNIT_HARNESSES = frozenset({"copilot"})
"""Harnesses that report their cost in AI units instead of USD: GitHub Copilot's `github.copilot.nano_aiu`
on its agent spans (TEMPA-165)."""
NANO_PER_AI_UNIT = 1_000_000_000


def ai_units(harness: str, agent_turns: int, nano_aiu: int) -> float | None:
    """AI units (AIU) a harness used, or None where it reports none: a harness without AI units, or Copilot
    with no agent turn exported in the period. A missing number never reads as free (TEMPA-127)."""
    if harness not in AI_UNIT_HARNESSES or not agent_turns:
        return None
    return round(nano_aiu / NANO_PER_AI_UNIT, 4)


def harness_use(
    store: TelemetryStore,
    tenant: str,
    scopes: Sequence[Path],
    start: datetime,
    end: datetime,
    harness: str | None = None,
) -> list[dict[str, Any]]:
    """Adoption, Tempa's decisions and cost per team and harness. Cost is in USD where the harness reports
    it and in AI units for Copilot; None where the harness reports none, so a missing number never reads as
    free."""
    rows = store.harness_use(tenant, scopes, start, end, harness)
    return [
        {
            "team": r["team"],
            "harness": r["harness"],
            "active_developers": r["active_developers"],
            "sessions": r["sessions"],
            "prompts": r["prompts"],
            "tokens": int(r["tokens"]) if reports_tokens(r["harness"]) else None,
            "cost_usd": round(r["cost_usd"], 4) if reports_cost(r["harness"]) else None,
            "ai_units": ai_units(r["harness"], r["agent_turns"], r["nano_aiu"]),
            "policy_denials": r["policy_denials"],
            "decisions": {
                "allow": r["decisions_allow"],
                "ask": r["decisions_ask"],
                "deny": r["decisions_deny"],
            },
        }
        for r in rows
    ]
