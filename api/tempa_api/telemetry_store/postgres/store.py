"""The Postgres telemetry store (TEMPA-329): `TEMPA_TELEMETRY_STORE=postgres`.

tempa-api writes what ingest accepted into `telemetry_logs`, `telemetry_spans` and `telemetry_metrics`
(migration 0065: day partitions, row-level security per tenant) in the installation's own database, and the
SQL in `sql/` answers the same questions as the ClickHouse store, with the same rows
(tests/integration/test_store_parity.py, TEMPA-331). No extension and no other service: it runs on Azure
Database for PostgreSQL Flexible Server, or any Postgres 14 or later.

Every read and write runs in a transaction bound to the tenant it names (`tempa.tenant_id`, the policy of
every tenant table), as the app role: a query can only ever see that tenant's rows. Times come back as text in
the formats of the row types (`telemetry_store/rows.py`): whole seconds for a session's start and last
activity, microseconds for a decision, and nine digits (Postgres keeps microseconds) for work events.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from functools import cache
from pathlib import Path as FsPath
from typing import Any, cast

from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from sqlalchemy import Column, Connection, Engine, MetaData, Table, func, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.types import BigInteger, Boolean, DateTime, Float, Integer, Text

from tempa_api import timing
from tempa_api.auth.principal import Path
from tempa_api.db.rls import bind_connection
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
from tempa_api.telemetry_store.postgres import otlp
from tempa_api.ttl_cache import TtlCache

SQL_DIR = FsPath(__file__).resolve().parent / "sql"
TABLES = (
    "telemetry_logs",
    "telemetry_spans",
    "telemetry_metrics",
    "telemetry_session_days",
    "telemetry_decision_days",
)
STATEMENT_TIMEOUT_MS = 20_000
"""Postgres's own limit per query, as ClickHouse's `max_execution_time`."""


@cache
def sql(name: str) -> str:
    """A query of `sql/` without its comment lines (their `:name`s would read as parameters), with the shared
    CTEs it names put in."""
    body = _uncommented(name)
    for part in ("sessions", "decisions", "work"):
        body = body.replace("{" + part + "}", _uncommented(part))
    return body


def _uncommented(name: str) -> str:
    lines = (SQL_DIR / f"{name}.sql").read_text().splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("--"))


def _second(value: datetime) -> datetime:
    """A bound as the ClickHouse store sends it: whole seconds, UTC."""
    return value.astimezone(UTC).replace(microsecond=0)


def _paths(scopes: Sequence[Path]) -> list[str]:
    return [".".join(s) for s in scopes]


def text_seconds(value: datetime | None) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S") if value else ""


def text_micros(value: datetime | None) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f") if value else ""


def text_nanos(value: datetime | None) -> str:
    return text_micros(value) + "000" if value else ""


def _people(value: Any) -> list[tuple[str, str, str]]:
    return [(str(h), str(stamp), str(node)) for h, stamp, node in value or []]


metadata = MetaData()


def _common() -> list[Column[Any]]:
    return [
        Column("tenant_id", Text, nullable=False),
        Column("ts", DateTime(timezone=True), nullable=False),
        Column("retention_days", Integer, nullable=False),
        Column("node", Text),
        Column("node_path", Text),
        Column("team", Text),
        Column("device", Text),
        Column("user_hash", Text),
        Column("profile_version", Text),
        Column("service", Text),
        Column("harness", Text),
        Column("session_id", Text),
        Column("attributes", JSONB),
        Column("resource", JSONB),
    ]


LOGS = Table(
    "telemetry_logs",
    metadata,
    *_common(),
    Column("event", Text),
    Column("activity", Text),
    Column("work_board", Text),
    Column("decision", Text),
    Column("policy_ids", ARRAY(Text)),
    Column("amount", Float),
    Column("body", Text),
)
SPANS = Table(
    "telemetry_spans",
    metadata,
    *_common(),
    Column("span_name", Text),
    Column("trace_id", Text),
    Column("span_id", Text),
    Column("duration_ms", Float),
    Column("status", Text),
    Column("conversation_id", Text),
    Column("operation", Text),
    Column("amount", Float),
    Column("nano_aiu", BigInteger),
)
METRICS = Table(
    "telemetry_metrics",
    metadata,
    *_common(),
    Column("metric", Text),
    Column("kind", Text),
    Column("value", Float),
    Column("is_delta", Boolean),
)
SESSION_DAYS = Table(
    "telemetry_session_days",
    metadata,
    Column("tenant_id", Text, nullable=False),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("session_id", Text, nullable=False),
    Column("retention_kind", Text, nullable=False),
    Column("retention_days", Integer, nullable=False),
    Column("node", Text),
    Column("node_path", Text),
    Column("team", Text),
    Column("device", Text),
    Column("user_hash", Text),
    Column("seen_harness", Text),
    Column("first_at", DateTime(timezone=True)),
    Column("last_at", DateTime(timezone=True)),
    Column("prompts", BigInteger),
    Column("tool_results", BigInteger),
    Column("policy_denials", BigInteger),
    Column("cost_usd", Float),
    Column("counted_tokens", Float),
    Column("token_points", BigInteger),
    Column("agent_turn_tokens", Float),
)
"""The tables as Core tables, for the writes only (they are not ORM models: the tenant export leaves telemetry
out, as it does ClickHouse's)."""

_ROLLUP_KEY = (
    "tenant_id",
    "ts",
    "session_id",
    "retention_kind",
    "retention_days",
    "node_path",
    "node",
    "team",
    "device",
    "user_hash",
)
_SUMMED = ("prompts", "tool_results", "policy_denials", "cost_usd", "counted_tokens", "token_points")
_upsert = postgresql.insert(SESSION_DAYS)
SESSION_DAYS_UPSERT = _upsert.on_conflict_do_update(
    index_elements=list(_ROLLUP_KEY),
    set_={c: SESSION_DAYS.c[c] + _upsert.excluded[c] for c in (*_SUMMED, "agent_turn_tokens")}
    | {
        "first_at": func.least(SESSION_DAYS.c.first_at, _upsert.excluded.first_at),
        "last_at": func.greatest(SESSION_DAYS.c.last_at, _upsert.excluded.last_at),
        "seen_harness": func.greatest(SESSION_DAYS.c.seen_harness, _upsert.excluded.seen_harness),
    },
)
"""Adds a batch's partial totals to the rollup, as ClickHouse's AggregatingMergeTree merges them."""

DECISION_DAYS = Table(
    "telemetry_decision_days",
    metadata,
    Column("tenant_id", Text, nullable=False),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("retention_days", Integer, nullable=False),
    Column("node_path", Text),
    Column("node", Text),
    Column("team", Text),
    Column("harness", Text),
    Column("policy_id", Text),
    Column("decision", Text),
    Column("outcome", Text),
    Column("decisions", BigInteger),
    Column("decision_events", BigInteger),
)
_decisions = postgresql.insert(DECISION_DAYS)
DECISION_DAYS_UPSERT = _decisions.on_conflict_do_update(
    index_elements=[
        "tenant_id",
        "ts",
        "retention_days",
        "node_path",
        "node",
        "team",
        "harness",
        "policy_id",
        "decision",
    ],
    set_={c: DECISION_DAYS.c[c] + _decisions.excluded[c] for c in ("decisions", "decision_events")},
)

CACHE_SECONDS = 60.0
RESULT_CACHE: TtlCache[list[dict[str, Any]]] = TtlCache(CACHE_SECONDS, 512)
"""The dashboards' minute cache of this store's answers, keyed by tenant first."""

_PARTITIONS: set[date] = set()
"""Days whose partitions this process made sure of."""


class PostgresStore:
    """The telemetry store in the installation's Postgres. `cache` answers repeated questions (the
    dashboards'); `clock` is the store's now (the asks' pending window, the retention)."""

    kind = "postgres"
    can_delete = True

    def __init__(
        self,
        engine: Engine,
        cache: TtlCache[list[dict[str, Any]]] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.engine = engine
        self.cache = cache
        self.clock = clock

    def cached(self) -> "PostgresStore":
        return PostgresStore(self.engine, RESULT_CACHE, self.clock)

    def probe(self) -> dict[str, Any]:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1 FROM telemetry_logs LIMIT 0"))
        except SQLAlchemyError as exc:
            return {"configured": True, "reachable": False, "error": type(exc).__name__}
        return {"configured": True, "reachable": True, "error": None}

    # --- plumbing -------------------------------------------------------------------------------------------

    def _bound(self, conn: Connection, tenant: str) -> None:
        if not tenant:
            raise ValueError("a telemetry query is always bound to a tenant")
        bind_connection(conn, tenant)
        conn.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))

    def _rows(self, tenant: str, name: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        if "since" in params:
            params = dict(params) | {"since_day": _midnight_after(params["since"])}
        if "from" in params and "to" in params:
            params = dict(params) | {
                "from_day": _midnight_after(params["from"]),
                "to_day": _midnight_before(params["to"]),
            }
        key = (tenant, name, tuple(sorted((k, repr(v)) for k, v in params.items())))
        if self.cache is not None:
            hit = self.cache.get(key)
            if hit is not None:
                timing.record(timing.QueryTiming(name, 0.0, cached=True), tenant)
                return [dict(r) for r in hit]
        started = time.perf_counter()
        try:
            with self.engine.connect() as conn, conn.begin():
                self._bound(conn, tenant)
                rows = [
                    dict(r)
                    for r in conn.execute(text(sql(name)), {"tenant": tenant} | dict(params)).mappings()
                ]
        except SQLAlchemyError as exc:
            raise StoreUnavailable(f"postgres: {type(exc).__name__}") from exc
        timing.record(timing.QueryTiming(name, time.perf_counter() - started, len(rows)), tenant)
        if self.cache is not None:
            self.cache.put(key, rows)
        return [dict(r) for r in rows]

    def _execute(self, tenant: str, statement: str, params: Mapping[str, Any]) -> Any:
        try:
            with self.engine.connect() as conn, conn.begin():
                self._bound(conn, tenant)
                return conn.execute(text(statement), {"tenant": tenant} | dict(params))
        except SQLAlchemyError as exc:
            raise StoreUnavailable(f"postgres: {type(exc).__name__}") from exc

    # --- writing (ingest) -----------------------------------------------------------------------------------

    def write(self, tenant: str, export: Message) -> int:
        """Store one export ingest has processed (logs, spans or metrics); returns the rows written. Raises
        `StoreUnavailable` when Postgres does not take them (ingest answers 503, the client sends again)."""
        if isinstance(export, ExportLogsServiceRequest):
            return self._write(tenant, LOGS, otlp.log_rows(export))
        if isinstance(export, ExportTraceServiceRequest):
            return self._write(tenant, SPANS, otlp.span_rows(export))
        if isinstance(export, ExportMetricsServiceRequest):
            return self._write(tenant, METRICS, otlp.metric_rows(export))
        raise TypeError(f"not an OTLP export: {type(export).__name__}")

    def _write(self, tenant: str, table: Table, rows: list[dict[str, Any]]) -> int:
        """Insert the rows of one export (ingest stamped them all with `tenant`), making sure each day has
        its partition first. One transaction: all or nothing."""
        rows = [r for r in rows if r["tenant_id"] == tenant]
        if not rows:
            return 0
        days = {r["ts"].date() for r in rows}
        try:
            self._ensure_partitions(days - _PARTITIONS)
            self._insert(tenant, table, rows)
        except SQLAlchemyError:
            # Another replica's retention may have dropped a day this process knew: make sure again, once.
            _PARTITIONS.difference_update(days)
            try:
                self._ensure_partitions(days)
                self._insert(tenant, table, rows)
            except SQLAlchemyError as exc:
                raise StoreUnavailable(f"postgres: {type(exc).__name__}") from exc
        return len(rows)

    def _ensure_partitions(self, days: set[date]) -> None:
        """The partitions of the days, each range in a short transaction of its own (creating a partition
        locks its parent table)."""
        for first, last in _ranges(sorted(days)):
            with self.engine.connect() as conn, conn.begin():
                conn.execute(
                    text("SELECT telemetry_ensure_partitions(:first, :last)"), {"first": first, "last": last}
                )
        _PARTITIONS.update(days)

    def _insert(self, tenant: str, table: Table, rows: list[dict[str, Any]]) -> None:
        """The rows and their sessions' partial totals per day, in one transaction."""
        parts = otlp.session_days(table.name, rows)
        decisions = otlp.decision_days(rows) if table is LOGS else []
        with self.engine.connect() as conn, conn.begin():
            self._bound(conn, tenant)
            conn.execute(table.insert(), rows)
            if parts:
                conn.execute(SESSION_DAYS_UPSERT, parts)
            if decisions:
                conn.execute(DECISION_DAYS_UPSERT, decisions)

    # --- the KPIs -------------------------------------------------------------------------------------------

    def _kpi(
        self,
        name: str,
        tenant: str,
        scopes: Sequence[Path],
        start: datetime,
        end: datetime,
        harness: str | None,
    ) -> list[dict[str, Any]]:
        start, end = _second(start), _second(end)
        params = {
            "paths": _paths(scopes),
            "from": start,
            "to": end,
            "since": start - timedelta(days=1),
            "harness": harness or "",
        }
        return self._rows(tenant, name, params)

    def active_use(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[ActiveUseRow]:
        rows = self._kpi("active_use", tenant, scopes, start, end, harness)
        return [
            ActiveUseRow(
                team=r["team"],
                week=r["week"],
                active_developers=int(r["active_developers"]),
                sessions=int(r["sessions"]),
            )
            for r in rows
        ]

    def policy_decisions(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[PolicyDecisionRow]:
        rows = self._kpi("policy_decisions", tenant, scopes, start, end, harness)
        return [
            PolicyDecisionRow(
                team=r["team"],
                policy_id=r["policy_id"],
                decision=r["decision"],
                decisions=int(r["decisions"]),
            )
            for r in rows
        ]

    def harness_use(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[HarnessUseRow]:
        rows = self._kpi("harness_use", tenant, scopes, start, end, harness)
        return [
            HarnessUseRow(
                team=r["team"],
                harness=r["harness"],
                active_developers=int(r["active_developers"]),
                sessions=int(r["sessions"]),
                prompts=int(r["prompts"]),
                tokens=float(r["tokens"]),
                cost_usd=float(r["cost_usd"]),
                policy_denials=int(r["policy_denials"]),
                decisions_allow=int(r["decisions_allow"]),
                decisions_ask=int(r["decisions_ask"]),
                decisions_deny=int(r["decisions_deny"]),
                agent_turns=int(r["agent_turns"]),
                nano_aiu=int(r["nano_aiu"]),
            )
            for r in rows
        ]

    def active_developers(self, tenant: str, start: datetime, end: datetime) -> list[TeamActiveRow]:
        start, end = _second(start), _second(end)
        params = {"from": start, "to": end, "since": start - timedelta(days=1)}
        return [
            TeamActiveRow(team=r["team"], active_developers=int(r["active_developers"]))
            for r in self._rows(tenant, "team_active", params)
        ]

    # --- the work board -------------------------------------------------------------------------------------

    def work_now(
        self, tenant: str, scopes: Sequence[Path], since: datetime, window: datetime, history: datetime
    ) -> list[NowRow]:
        params = {
            "paths": _paths(scopes),
            "live": _second(since),
            "window": _second(window),
            "since": _second(history),
        }
        return [
            NowRow(
                session_id=r["session_id"],
                team=r["team"],
                node=r["node"],
                node_path=r["node_path"],
                user_hash=r["user_hash"],
                started_at=text_seconds(r["started_at"]),
                last_seen_at=text_seconds(r["last_seen_at"]),
                prompts=int(r["prompts"]),
                tool_calls=int(r["tool_calls"]),
                cost_usd=float(r["cost_usd"]),
                harness=r["harness"],
                key=r["key"],
                url=r["url"],
                title=r["title"],
                tracker=r["tracker"],
                branch=r["branch"],
                cleared=bool(r["cleared"]),
                item_at=text_nanos(r["item_at"]),
                step=r["step"],
                sub_step=r["sub_step"],
                step_at=text_nanos(r["step_at"]),
                work_board=r["work_board"],
            )
            for r in self._rows(tenant, "now", params)
        ]

    def live_sessions(self, tenant: str, scopes: Sequence[Path], since: datetime) -> list[str]:
        params = {"paths": _paths(scopes), "since": _second(since)}
        return [r["session_id"] for r in self._rows(tenant, "live_sessions", params)]

    def policy_sessions(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, policy: str
    ) -> list[str]:
        params = {"paths": _paths(scopes), "from": _second(start), "to": _second(end), "policy": policy}
        return [r["session_id"] for r in self._rows(tenant, "policy_sessions", params)]

    def _items(
        self, name: str, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[dict[str, Any]]:
        params = {
            "paths": _paths(scopes),
            "from": _second(start),
            "to": _second(end),
            "window": _second(window),
        }
        return self._rows(tenant, name, params)

    def work_items(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[ItemRow]:
        return [
            ItemRow(
                key=r["key"],
                item_url=r["item_url"],
                item_title=r["item_title"],
                item_tracker=r["item_tracker"],
                item_team=r["item_team"],
                first_at=text_nanos(r["first_at"]),
                last_at=text_nanos(r["last_at"]),
                latest_step=r["latest_step"],
                latest_sub_step=r["latest_sub_step"],
                step_at=text_nanos(r["step_at"]),
                delivered_at=text_nanos(r["delivered_at"]),
                session_ids=list(r["session_ids"]),
                people=_people(r["people"]),
            )
            for r in self._items("items", tenant, scopes, start, end, window)
        ]

    def work_delivered(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[DeliveredRow]:
        return [
            DeliveredRow(
                key=r["key"],
                url=r["url"],
                title=r["title"],
                tracker=r["tracker"],
                team=r["team"],
                first_at=text_nanos(r["first_at"]),
                delivered_at=text_nanos(r["delivered_at"]),
                session_ids=list(r["session_ids"]),
                people=_people(r["people"]),
                steps=[(str(at), str(step), str(sub)) for at, step, sub in r["steps"]],
            )
            for r in self._items("delivered", tenant, scopes, start, end, window)
        ]

    def session_totals(
        self, tenant: str, sessions: Sequence[str], history: datetime
    ) -> list[SessionTotalsRow]:
        params = {"sessions": list(sessions), "since": _second(history)}
        return [
            SessionTotalsRow(
                session_id=r["session_id"],
                cost_usd=float(r["cost_usd"]),
                tokens=float(r["tokens"]),
                harness=r["harness"],
            )
            for r in self._rows(tenant, "session_totals", params)
        ]

    def item_changes(
        self, tenant: str, scopes: Sequence[Path], key: str, since: datetime
    ) -> list[ItemChangeRow]:
        params = {"paths": _paths(scopes), "key": key, "window": _second(since)}
        return [
            ItemChangeRow(
                session_id=r["session_id"],
                at=text_nanos(r["at"]),
                item_key=r["item_key"],
                cleared=bool(r["cleared"]),
            )
            for r in self._rows(tenant, "item_sessions", params)
        ]

    def item_events(
        self, tenant: str, scopes: Sequence[Path], sessions: Sequence[str], since: datetime
    ) -> list[ItemEventRow]:
        params = {"paths": _paths(scopes), "sessions": list(sessions), "since": _second(since)}
        rows = self._rows(tenant, "item_events", params)
        return [cast(ItemEventRow, r | {"at": text_nanos(r["at"])}) for r in rows]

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
            "paths": _paths(scopes),
            "previous": _second(previous),
            "from": _second(start),
            "to": _second(end),
            "harness": harness or "",
            "limit": limit,
        }
        return [
            AskRow(
                policies=list(r["policies"]),
                command_shape=r["command_shape"],
                tool_name=r["tool_name"],
                asks=int(r["asks"]),
                previous_asks=int(r["previous_asks"]),
                approved=int(r["approved"]),
                rejected=int(r["rejected"]),
                abandoned=int(r["abandoned"]),
                pending=int(r["pending"]),
                developers=int(r["developers"]),
                approving_developers=int(r["approving_developers"]),
                teams=int(r["teams"]),
            )
            for r in self._rows(tenant, "asks_report", params)
        ]

    def own_decisions(
        self, tenant: str, user_hash: str, start: datetime, end: datetime, limit: int
    ) -> list[DecisionRow]:
        params = {"user": user_hash, "from": _second(start), "to": _second(end), "limit": limit}
        return [
            DecisionRow(
                at=text_micros(r["at"]),
                session_id=r["session_id"],
                node=r["node"],
                team=r["team"],
                harness=r["harness"],
                tool_name=r["tool_name"],
                decision=r["decision"],
                policy_ids=list(r["policy_ids"]),
                reason=r["reason"],
                user_hash=r["user_hash"],
            )
            for r in self._rows(tenant, "my_decisions", params)
        ]

    # --- usage metering -------------------------------------------------------------------------------------

    def records_by_day(self, tenant: str, first: date, last: date) -> list[DayRecordsRow]:
        start = datetime(first.year, first.month, first.day, tzinfo=UTC)
        end = datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(days=1)
        return [
            DayRecordsRow(day=r["day"], records=int(r["records"]), people=list(r["people"]))
            for r in self._rows(tenant, "records_by_day", {"start": start, "end": end})
        ]

    # --- privacy: retention and deletion --------------------------------------------------------------------

    def retention_limits(self, retention: Retention) -> list[Limit]:
        events, aggregates = retention.events_days, retention.aggregates_days
        return [
            Limit("telemetry_logs", "ts", events),
            Limit("telemetry_spans", "ts", events),
            Limit("telemetry_metrics", "ts", aggregates),
            # The rollup's rows keep the retention of the rows they add up; last, as in ClickHouse.
            Limit("telemetry_session_days", "ts", events, "events"),
            Limit("telemetry_session_days", "ts", aggregates, "aggregates"),
            Limit("telemetry_decision_days", "ts", events),
        ]

    def has_older(self, tenant: str, limit: Limit) -> bool:
        where, params = self._older(limit)
        statement = f"SELECT EXISTS (SELECT 1 FROM {_table(limit)} WHERE {where}) AS found"
        return bool(self._execute(tenant, statement, params).scalar())

    def delete_older(self, tenant: str, limit: Limit) -> None:
        where, params = self._older(limit)
        self._execute(tenant, f"DELETE FROM {_table(limit)} WHERE {where}", params)

    def _older(self, limit: Limit) -> tuple[str, dict[str, Any]]:
        """The rows of the bound tenant older than the limit; the table and kind are the store's own."""
        where = "tenant_id = :tenant AND ts < :before"
        params: dict[str, Any] = {"before": self.clock() - timedelta(days=int(limit.days))}
        if limit.retention_kind is not None:
            where += " AND retention_kind = :kind"
            params["kind"] = limit.retention_kind
        return where, params

    def delete_tenant(self, tenant: str) -> None:
        for table in TABLES:
            self._execute(tenant, f"DELETE FROM {table} WHERE tenant_id = :tenant", {})

    def expire(self) -> int:
        """Drop the day partitions whose every row is past its stamped retention, and delete the rows past it
        in the others (`telemetry_expire`, migration 0065). Returns the partitions dropped."""
        try:
            with self.engine.connect() as conn, conn.begin():
                dropped = conn.execute(text("SELECT telemetry_expire(:now)"), {"now": self.clock()}).scalar()
        except SQLAlchemyError as exc:
            raise StoreUnavailable(f"postgres: {type(exc).__name__}") from exc
        _PARTITIONS.clear()
        return int(dropped or 0)


def _midnight_after(at: datetime) -> datetime:
    """The first midnight (UTC) at or after `at`: where the sessions' rollup takes over from the raw rows."""
    midnight = at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight if midnight == at else midnight + timedelta(days=1)


def _midnight_before(at: datetime) -> datetime:
    """The last midnight (UTC) at or before `at`: where the decisions' rollup hands back to the raw rows."""
    return at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def _table(limit: Limit) -> str:
    """The limit's table, one of the store's own: nothing from outside reaches the SQL text."""
    if limit.table not in TABLES:
        raise ValueError(f"not a telemetry table: {limit.table!r}")
    return limit.table


def _ranges(days: Sequence[date]) -> list[tuple[date, date]]:
    """Sorted days as ranges of at most 32 consecutive days (what `telemetry_ensure_partitions` takes)."""
    out: list[tuple[date, date]] = []
    for day in days:
        if out and day - out[-1][1] == timedelta(days=1) and (day - out[-1][0]).days < 32:
            out[-1] = (out[-1][0], day)
        else:
            out.append((day, day))
    return out
