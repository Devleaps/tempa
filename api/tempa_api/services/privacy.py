"""What a tenant's telemetry keeps (TEMPA-292): each node's switches as its developers get them, and whether
the retention purge deletes. For the Privacy page of platform owners and auditors of the whole tenant; the
fields themselves are on the public page "What Tempa collects", which carries no tenant data. The evidence
module's report and DPIA starter (TEMPA-293, TEMPA-324) read the settings per node from here, so all say the
same.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api import providers
from tempa_api.config import Settings
from tempa_api.db.models import DecisionTrail, DecisionTrailSession
from tempa_api.profile.resolver import SCALAR_DEFAULTS, UserContext, resolve, work_board_visibility
from tempa_api.services import session_trail
from tempa_api.services.config import live_model
from tempa_api.telemetry_store import stores
from tempa_config.model import ConfigModel


def account_policy(value: Any) -> dict[str, Any]:
    """A node's `account_policy` with the defaults filled in (TEMPA-132)."""
    default = dict(SCALAR_DEFAULTS["account_policy"])
    return default | (value if isinstance(value, dict) else {})


def node_settings(model: ConfigModel, version: str, now: datetime) -> list[dict[str, Any]]:
    """Per node of the config, parents first: whether telemetry is on, whether prompt text and tool details
    are captured, whether the work board names people (and the decision that allows it) and the Claude
    account policy, as a developer on that node gets them. Pure."""
    rows = []
    for node_id, node in model.nodes.items():
        profile = resolve(model, version=version, user=UserContext(), repo=None, now=now, node_id=node_id)
        settings = profile.profile.settings
        board = settings["work_board"].value
        rows.append(
            {
                "node": node_id,
                "path": node.dotted_path,
                "kind": node.kind,
                "telemetry": profile.profile.telemetry.enabled,
                "prompts": profile.profile.telemetry.log_prompts,
                "tool_details": profile.profile.telemetry.log_tool_details,
                "work_board": work_board_visibility(profile.profile),
                "approved_ref": board.get("approved_ref") if isinstance(board, dict) else None,
                "account_policy": account_policy(settings["account_policy"].value),
                "decision_trail": settings["decision_trail"].value is True,
            }
        )
    return rows


def decision_trail(session: Session, settings: Settings, tenant_id: str) -> dict[str, Any]:
    """The decision trail (#678) as it applies: whether the plan includes it (`needs_plan` names the plan
    that does when not), how long a pull request's trail and a session without one are kept, and how many of
    each the tenant keeps now."""
    access = providers.active().entitlements.decision_trail(session, settings, tenant_id)
    count = session.scalar(
        select(func.count()).select_from(DecisionTrail).where(DecisionTrail.tenant_id == tenant_id)
    )
    sessions = session.scalar(
        select(func.count())
        .select_from(DecisionTrailSession)
        .where(DecisionTrailSession.tenant_id == tenant_id)
    )
    kept = session_trail.retention(session, settings, tenant_id)
    return {
        "included": access.allowed,
        "needs_plan": None if access.allowed else access.needs_plan,
        "retention_days": kept.linked,
        "unlinked_retention_days": kept.unlinked,
        "trails": int(count or 0),
        "sessions": int(sessions or 0),
    }


def nodes(session: Session, tenant_id: str, now: datetime) -> tuple[str | None, list[dict[str, Any]]]:
    """The live version and every node's settings in it, sorted by path. No live version: (None, [])."""
    live = live_model(session, tenant_id)
    if live is None:
        return None, []
    version, model = live
    rows = node_settings(model, version.source_ref, now)
    return version.source_ref, sorted(rows, key=lambda row: str(row["path"]))


def purge(settings: Settings) -> dict[str, Any]:
    """How often the retention purge runs, and whether it deletes: only with a telemetry store that may (on
    ClickHouse, a writer user)."""
    hours = settings.telemetry_retention_purge_hours
    return {"every_hours": hours, "deletes": hours > 0 and stores.deleter(settings) is not None}
