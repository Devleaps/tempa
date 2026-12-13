"""How long a tenant keeps its telemetry (TEMPA-285). Pure: no I/O, so the token, the plan's usage figure and
the purge job all work it out the same way.

Three places say how long, in days, for events (logs and spans) and aggregates (metrics):

1. `telemetry_retention` in the tenant's platform settings: what its platform owner chose in Settings or with
   the MCP tool (`PATCH /v1/tenant/settings`, which refuses a value longer than the plan);
2. `retention_days: {events, aggregates}` in the tenant's `tenant.yaml`;
3. the installation's defaults (`TEMPA_TELEMETRY_RETENTION_EVENTS_DAYS`, `..._AGGREGATES_DAYS`).

The first one that sets a value wins. The plan's `telemetry_retention_days` then caps both: a tenant keeps
nothing longer than its plan says, whatever the other three say. A plan without a limit (null, "Custom")
caps nothing.
"""

from collections.abc import Mapping
from typing import Any

from tempa_api.telemetry.token import Retention

MAX_DAYS = 3650


def _days(value: Any) -> int | None:
    """`value` when it is a usable number of days, else None (a bad stored value counts as unset)."""
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_DAYS:
        return value
    return None


def _first(*values: Any) -> int | None:
    return next((days for days in map(_days, values) if days is not None), None)


def effective_retention(
    default: Retention,
    config_days: Mapping[str, Any] | None = None,
    chosen: Mapping[str, Any] | None = None,
    cap: int | None = None,
) -> Retention:
    """The retention that applies: `chosen` (the platform setting, `{events_days, aggregates_days}`), else
    `config_days` (tenant.yaml's `retention_days`, `{events, aggregates}`), else `default`, each capped at
    `cap` (the plan's `telemetry_retention_days`; None: no cap)."""
    chosen = chosen if isinstance(chosen, Mapping) else {}
    config_days = config_days if isinstance(config_days, Mapping) else {}
    events = _first(chosen.get("events_days"), config_days.get("events")) or default.events_days
    aggregates = (
        _first(chosen.get("aggregates_days"), config_days.get("aggregates")) or default.aggregates_days
    )
    if cap is not None:
        limit = max(1, cap)
        events, aggregates = min(events, limit), min(aggregates, limit)
    return Retention(events_days=events, aggregates_days=aggregates)


def beyond_cap(chosen: Mapping[str, int | None], cap: int | None) -> dict[str, int]:
    """The values of `chosen` that are longer than `cap` (empty: none, or no cap). Pure."""
    if cap is None:
        return {}
    return {key: days for key, days in chosen.items() if days is not None and days > cap}
