"""Which telemetry store this installation uses (`TEMPA_TELEMETRY_STORE`, TEMPA-328, TEMPA-329)."""

from typing import Any

from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.telemetry_store import TelemetryStore
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tempa_api.telemetry_store.postgres import PostgresStore


def from_settings(settings: Settings) -> TelemetryStore | None:
    """The configured store, or None when there is none (the telemetry screens then answer 503)."""
    if settings.telemetry_store_kind == "clickhouse":
        return ClickHouseStore.from_settings(settings)
    if settings.telemetry_store_kind == "postgres":
        return PostgresStore(get_engine(settings))
    return None


def deleter(settings: Settings) -> TelemetryStore | None:
    """The store when it may delete (the retention purge, a deleted tenant's telemetry), else None."""
    store = from_settings(settings)
    return store if store is not None and store.can_delete else None


def probe(settings: Settings) -> dict[str, Any]:
    """Whether the store answers, for the installation's health; never raises."""
    store = from_settings(settings)
    if store is None:
        return {"configured": False, "reachable": None, "error": None}
    return store.probe()
