"""A tenant's telemetry retention as it applies (TEMPA-285, `telemetry.retention`): its platform owner's
setting, else tenant.yaml, else the installation's default, capped by the entitlements provider (TEMPA-321:
the plan with Tempa Cloud, no cap in Community). What its telemetry token carries and what the retention purge
deletes beyond."""

from sqlalchemy.orm import Session

from tempa_api import providers
from tempa_api.config import Settings
from tempa_api.db.models import Tenant
from tempa_api.services import tenant_settings
from tempa_api.telemetry.retention import effective_retention
from tempa_api.telemetry.token import Retention


def default_retention(settings: Settings) -> Retention:
    return Retention(
        events_days=settings.telemetry_retention_events_days,
        aggregates_days=settings.telemetry_retention_aggregates_days,
    )


def applied(session: Session, settings: Settings, tenant: str, cap: int | None) -> Retention:
    """The retention with `cap` (None: no cap), in a session that sees the tenant's row."""
    row = session.get(Tenant, tenant)
    chosen = tenant_settings.stored_platform(row.platform_settings if row else None).telemetry_retention
    return effective_retention(
        default_retention(settings),
        ((row.settings if row else None) or {}).get("retention_days"),
        chosen.model_dump() if chosen else None,
        cap,
    )


def telemetry_retention(session: Session, settings: Settings, tenant: str) -> Retention:
    """The retention that applies, capped as the active entitlements say."""
    cap = providers.active().entitlements.retention_cap(session, settings, tenant)
    return applied(session, settings, tenant, cap.days)
