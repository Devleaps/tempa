"""The ClickHouse telemetry store: the Collector's ClickHouse exporter writes the otel_* tables, the views
in deploy/clickhouse/views.sql read them, and the SQL in `sql/` asks the questions (TEMPA-328).

Every query runs as the reader (`TEMPA_CLICKHOUSE_USER`) bound to the tenant, so the row policies let only
its rows through, and filters on the tenant too. Deletes run as the writer (`TEMPA_CLICKHOUSE_WRITER_*`);
without one the store cannot delete.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime
from functools import cache
from pathlib import Path as FsPath
from typing import Any, cast

import httpx

from tempa_api.auth.principal import Path
from tempa_api.config import Settings
from tempa_api.telemetry.token import Retention
from tempa_api.telemetry_store import (
    ActiveUseRow,
    AskRow,
    DayRecordsRow,
    DecisionRow,
    DeliveredRow,
    HarnessUseRow,
    ItemChangeRow,
    ItemEventRow,
    ItemRow,
    Limit,
    NowRow,
    PolicyDecisionRow,
    SessionTotalsRow,
    StoreUnavailable,
    TeamActiveRow,
)
from tempa_api.telemetry_store.clickhouse.client import (
    RESULT_CACHE,
    TENANT_ID,
    CachedClickHouse,
    ClickHouse,
    ClickHouseClient,
    ClickHouseWriter,
    ch_array,
    ch_datetime,
)

SQL_DIR = FsPath(__file__).resolve().parent / "sql"

Readers = Callable[[str], ClickHouseClient]
"""A reader bound to the tenant it is given (its row policies)."""


@cache
def sql(name: str) -> str:
    return (SQL_DIR / f"{name}.sql").read_text()


def _paths(scopes: Sequence[Path]) -> str:
    return ch_array([".".join(s) for s in scopes])


def _typed(rows: Iterable[dict[str, Any]], ints: Sequence[str] = (), floats: Sequence[str] = ()) -> list[Any]:
    """ClickHouse's JSON as the row types: 64-bit counts arrive as text, sums of floats as numbers."""
    out = []
    for row in rows:
        typed = dict(row)
        for key in ints:
            if key in typed:
                typed[key] = int(float(typed[key]))
        for key in floats:
            if key in typed:
                typed[key] = float(typed[key])
        out.append(typed)
    return out


def _flag(value: Any) -> bool:
    return value in (True, 1, "1", "true")


ZERO_TIME = "1970-01-01"
"""ClickHouse's default DateTime: what a LEFT JOIN without a match, or a `minIf` over no row, gives."""


def _missing_times(row: dict[str, Any], keys: Sequence[str]) -> dict[str, Any]:
    """The row with its missing times as '' (rows.py), instead of ClickHouse's zero date."""
    return row | {k: "" for k in keys if str(row.get(k) or "").startswith(ZERO_TIME)}


def _people(row: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [(str(h), str(stamp), str(node)) for h, stamp, node in row["people"]]


# --- retention (TEMPA-285) ----------------------------------------------------------------------------------

EVENT_TABLES = (("otel_logs", "Timestamp"), ("otel_traces", "Timestamp"))
"""Events (logs, and GenAI spans, TEMPA-165) and the column their age is read from: the events retention."""
AGGREGATE_TABLES = tuple(
    (table, "TimeUnix")
    for table in (
        "otel_metrics_sum",
        "otel_metrics_gauge",
        "otel_metrics_histogram",
        "otel_metrics_exponential_histogram",
        "otel_metrics_summary",
    )
)
"""Metrics: the aggregates retention."""
ROLLUP_TABLES = (
    ("rollup_session_days", "events"),
    ("rollup_session_days", "aggregates"),
    ("rollup_decision_days", "events"),
    ("rollup_ask_calls", "events"),
    ("rollup_answer_calls", "events"),
)
"""The rollups (#674, deploy/clickhouse/views.sql): a row per day (per ask and answer for the asks report,
#679) with the tenant as a column and the retention of the raw rows it adds up (`retention_kind`). Last, so
the raw tables are purged even when a rollup fails."""
ROLLUP_DAY = "toDateTime(day)"
"""A rollup row's age: the start of its day, as its TTL counts it (never kept longer than its raw rows)."""


def limits(retention: Retention) -> list[Limit]:
    """Every telemetry table of a tenant with this retention, with its time column and days. Pure.

    ClickHouse drops a row when the retention stamped on it at ingest (`tempa.retention_days`, the TTLs in
    views.sql) has passed; a stamp never shrinks, so the purge deletes what a shorter retention no longer
    keeps."""
    days = {"events": retention.events_days, "aggregates": retention.aggregates_days}
    return (
        [Limit(t, c, days["events"]) for t, c in EVENT_TABLES]
        + [Limit(t, c, days["aggregates"]) for t, c in AGGREGATE_TABLES]
        + [Limit(t, ROLLUP_DAY, days[kind], kind) for t, kind in ROLLUP_TABLES]
    )


def older_than(tenant: str, limit: Limit) -> str:
    """The rows of `tenant` older than the limit. The tenant id is a slug and checked; the table, column and
    retention kind are the constants above; days is an int: nothing from outside reaches the SQL text
    unchecked."""
    if not TENANT_ID.match(tenant):
        raise ValueError(f"not a tenant id: {tenant!r}")
    age = f"{limit.column} < now() - toIntervalDay({int(limit.days)})"
    if limit.retention_kind is None:
        return f"ResourceAttributes['tempa.tenant'] = '{tenant}' AND {age}"
    if limit.retention_kind not in ("events", "aggregates"):
        raise ValueError(f"not a retention kind: {limit.retention_kind!r}")
    return f"tenant = '{tenant}' AND retention_kind = '{limit.retention_kind}' AND {age}"


# --- usage metering (TEMPA-072) -----------------------------------------------------------------------------

TELEMETRY_TABLES = (
    ("otel_logs", "Timestamp"),
    ("otel_traces", "Timestamp"),
    ("otel_metrics_sum", "TimeUnix"),
    ("otel_metrics_gauge", "TimeUnix"),
    ("otel_metrics_histogram", "TimeUnix"),
    ("otel_metrics_exponential_histogram", "TimeUnix"),
    ("otel_metrics_summary", "TimeUnix"),
)
"""Every table the exporter writes a tenant's records to (the ones with the tenant row policy), with its
time column."""

_PER_TABLE = """
    SELECT toDate({time}, 'UTC') AS d, ResourceAttributes['tempa.user'] AS u, count() AS n
    FROM {table}
    WHERE ResourceAttributes['tempa.tenant'] = {{tenant:String}}
      AND toDate({time}, 'UTC') BETWEEN {{first:Date}} AND {{last:Date}}
    GROUP BY d, u"""

RECORDS_SQL = (
    "-- query: records_by_day\n"
    "SELECT toString(d) AS day, sum(n) AS records, groupUniqArrayIf(u, u != '') AS people\nFROM\n("
    + "\n    UNION ALL".join(_PER_TABLE.format(table=table, time=time) for table, time in TELEMETRY_TABLES)
    + "\n)\nGROUP BY d\nORDER BY d\n"
)
"""Records and people per day of one tenant, straight from the exporter's tables (no view needed). Pseudonyms
only leave ClickHouse to be counted, never stored. The inner columns have their own names: ClickHouse
resolves an alias that shadows a column (`sum(records) AS records`) to itself."""


class ClickHouseStore:
    """The telemetry store on ClickHouse. `readers` gives a reader bound to a tenant; `writer` deletes (None:
    the store cannot delete)."""

    kind = "clickhouse"

    def __init__(
        self, readers: Readers, writer: ClickHouseWriter | None = None, url: str | None = None
    ) -> None:
        self.readers = readers
        self.writer = writer
        self.url = url
        self.can_delete = writer is not None

    @classmethod
    def from_settings(cls, settings: Settings) -> "ClickHouseStore":
        url = settings.clickhouse_url
        if not url:
            raise ValueError("the ClickHouse store needs TEMPA_CLICKHOUSE_URL")
        password = settings.clickhouse_password.get_secret_value() if settings.clickhouse_password else ""
        user, database = settings.clickhouse_user, settings.clickhouse_database

        def reader(tenant: str) -> ClickHouseClient:
            return ClickHouse(url, user, password, database, tenant=tenant)

        writer = None
        if settings.clickhouse_writer_user:
            secret = settings.clickhouse_writer_password
            writer = ClickHouseWriter(
                url, settings.clickhouse_writer_user, secret.get_secret_value() if secret else "", database
            )
        return cls(reader, writer, url)

    def cached(self) -> "ClickHouseStore":
        inner = self.readers

        def reader(tenant: str) -> ClickHouseClient:
            return CachedClickHouse(inner(tenant), tenant, RESULT_CACHE)

        return ClickHouseStore(reader, self.writer, self.url)

    def probe(self) -> dict[str, Any]:
        """Whether ClickHouse answers its `/ping` (no credentials needed)."""
        if not self.url:
            return {"configured": True, "reachable": None, "error": None}
        try:
            response = httpx.get(f"{self.url.rstrip('/')}/ping", timeout=3)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            return {"configured": True, "reachable": False, "error": type(exc).__name__}
        return {"configured": True, "reachable": True, "error": None}

    def _query(self, tenant: str, name: str, params: dict[str, str]) -> list[dict[str, Any]]:
        return self._run(tenant, sql(name), params)

    def _run(self, tenant: str, text: str, params: dict[str, str]) -> list[dict[str, Any]]:
        try:
            return self.readers(tenant).query(text, params)
        except httpx.HTTPError as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            raise StoreUnavailable(f"clickhouse: {type(exc).__name__}", status) from exc

    def _kpi(
        self,
        name: str,
        tenant: str,
        scopes: Sequence[Path],
        start: datetime,
        end: datetime,
        harness: str | None,
    ) -> list[dict[str, Any]]:
        params = {
            "tenant": tenant,
            "paths": _paths(scopes),
            "from": ch_datetime(start),
            "to": ch_datetime(end),
            "harness": harness or "",
        }
        return self._query(tenant, name, params)

    # --- the KPIs -------------------------------------------------------------------------------------------

    def active_use(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[ActiveUseRow]:
        rows = self._kpi("active_use", tenant, scopes, start, end, harness)
        return _typed(rows, ints=("active_developers", "sessions"))

    def policy_decisions(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[PolicyDecisionRow]:
        rows = self._kpi("policy_decisions", tenant, scopes, start, end, harness)
        return _typed(rows, ints=("decisions",))

    def harness_use(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[HarnessUseRow]:
        rows = self._kpi("harness_use", tenant, scopes, start, end, harness)
        counts = (
            "active_developers",
            "sessions",
            "prompts",
            "policy_denials",
            "decisions_allow",
            "decisions_ask",
            "decisions_deny",
            "agent_turns",
            "nano_aiu",
        )
        return _typed(rows, ints=counts, floats=("tokens", "cost_usd"))

    def active_developers(self, tenant: str, start: datetime, end: datetime) -> list[TeamActiveRow]:
        params = {"tenant": tenant, "from": ch_datetime(start), "to": ch_datetime(end)}
        return _typed(self._query(tenant, "team_active", params), ints=("active_developers",))

    # --- the work board -------------------------------------------------------------------------------------

    def work_now(
        self, tenant: str, scopes: Sequence[Path], since: datetime, window: datetime, history: datetime
    ) -> list[NowRow]:
        params = {
            "tenant": tenant,
            "paths": _paths(scopes),
            "since": ch_datetime(since),
            "window": ch_datetime(window),
            "history": ch_datetime(history),
        }
        rows = _typed(
            self._query(tenant, "now", params), ints=("prompts", "tool_calls"), floats=("cost_usd",)
        )
        return [
            cast(NowRow, _missing_times(r, ("item_at", "step_at")) | {"cleared": _flag(r.get("cleared"))})
            for r in rows
        ]

    def live_sessions(self, tenant: str, scopes: Sequence[Path], since: datetime) -> list[str]:
        params = {"tenant": tenant, "paths": _paths(scopes), "since": ch_datetime(since)}
        return [str(r["session_id"]) for r in self._query(tenant, "live_sessions", params)]

    def policy_sessions(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, policy: str
    ) -> list[str]:
        params = {
            "tenant": tenant,
            "paths": _paths(scopes),
            "from": ch_datetime(start),
            "to": ch_datetime(end),
            "policy": policy,
        }
        return [str(r["session_id"]) for r in self._query(tenant, "policy_sessions", params)]

    def _items(
        self, name: str, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[dict[str, Any]]:
        params = {
            "tenant": tenant,
            "paths": _paths(scopes),
            "from": ch_datetime(start),
            "to": ch_datetime(end),
            "window": ch_datetime(window),
        }
        return [r | {"people": _people(r)} for r in self._query(tenant, name, params)]

    def work_items(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[ItemRow]:
        rows = self._items("items", tenant, scopes, start, end, window)
        return _typed(_missing_times(r, ("step_at", "delivered_at")) for r in rows)

    def work_delivered(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[DeliveredRow]:
        rows = self._items("delivered", tenant, scopes, start, end, window)
        return _typed(r | {"steps": [(str(a), str(s), str(b)) for a, s, b in r["steps"]]} for r in rows)

    def session_totals(
        self, tenant: str, sessions: Sequence[str], history: datetime
    ) -> list[SessionTotalsRow]:
        params = {"tenant": tenant, "sessions": ch_array(list(sessions)), "history": ch_datetime(history)}
        return _typed(self._query(tenant, "session_totals", params), floats=("cost_usd", "tokens"))

    def item_changes(
        self, tenant: str, scopes: Sequence[Path], key: str, since: datetime
    ) -> list[ItemChangeRow]:
        params = {"tenant": tenant, "paths": _paths(scopes), "key": key, "since": ch_datetime(since)}
        rows = self._query(tenant, "item_sessions", params)
        return [cast(ItemChangeRow, r | {"cleared": _flag(r.get("cleared"))}) for r in rows]

    def item_events(
        self, tenant: str, scopes: Sequence[Path], sessions: Sequence[str], since: datetime
    ) -> list[ItemEventRow]:
        params = {
            "tenant": tenant,
            "paths": _paths(scopes),
            "sessions": ch_array(list(sessions)),
            "since": ch_datetime(since),
        }
        return _typed(self._query(tenant, "item_events", params))

    # --- Guardrails -----------------------------------------------------------------------------------------

    def asks(
        self,
        tenant: str,
        scopes: Sequence[Path],
        previous: datetime,
        start: datetime,
        end: datetime,
        harness: str | None,
        limit: int,
    ) -> list[AskRow]:
        params = {
            "tenant": tenant,
            "paths": _paths(scopes),
            "previous": ch_datetime(previous),
            "from": ch_datetime(start),
            "to": ch_datetime(end),
            "harness": harness or "",
            "limit": str(limit),
        }
        counts = (
            "asks",
            "previous_asks",
            "approved",
            "rejected",
            "abandoned",
            "pending",
            "developers",
            "approving_developers",
            "teams",
        )
        return _typed(self._query(tenant, "asks_report", params), ints=counts)

    def own_decisions(
        self, tenant: str, user_hash: str, start: datetime, end: datetime, limit: int
    ) -> list[DecisionRow]:
        params = {
            "tenant": tenant,
            "user": user_hash,
            "from": ch_datetime(start),
            "to": ch_datetime(end),
            "limit": str(limit),
        }
        return _typed(self._query(tenant, "my_decisions", params))

    # --- usage metering -------------------------------------------------------------------------------------

    def records_by_day(self, tenant: str, first: date, last: date) -> list[DayRecordsRow]:
        params = {"tenant": tenant, "first": first.isoformat(), "last": last.isoformat()}
        rows = self._run(tenant, RECORDS_SQL, params)
        return _typed(
            (
                {"day": str(r["day"]), "records": r["records"], "people": [str(p) for p in r["people"]]}
                for r in rows
            ),
            ints=("records",),
        )

    # --- privacy: retention and deletion --------------------------------------------------------------------

    def retention_limits(self, retention: Retention) -> list[Limit]:
        return limits(retention)

    def has_older(self, tenant: str, limit: Limit) -> bool:
        found = self._run(
            tenant, f"SELECT 1 AS found FROM {limit.table} WHERE {older_than(tenant, limit)} LIMIT 1", {}
        )
        return bool(found)

    def delete_older(self, tenant: str, limit: Limit) -> None:
        if self.writer is None:
            raise ValueError("no ClickHouse writer configured (TEMPA_CLICKHOUSE_WRITER_USER)")
        try:
            self.writer.delete(f"DELETE FROM {limit.table} WHERE {older_than(tenant, limit)}")
        except httpx.HTTPError as exc:
            raise StoreUnavailable(f"clickhouse: {type(exc).__name__}") from exc

    def delete_tenant(self, tenant: str) -> None:
        if self.writer is None:
            raise ValueError("no ClickHouse writer configured (TEMPA_CLICKHOUSE_WRITER_USER)")
        try:
            self.writer.delete_tenant(tenant)
        except httpx.HTTPError as exc:
            raise StoreUnavailable(f"{type(exc).__name__}: {exc}") from exc

    def expire(self) -> int:
        """Nothing to do: the TTLs in views.sql drop a row once its stamped retention has passed."""
        return 0
