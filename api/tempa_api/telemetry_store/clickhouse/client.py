"""The ClickHouse HTTP clients of the ClickHouse store: a reader bound to one tenant, its cached twin for the
dashboards, and the writer that deletes."""

import re
import time
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

from tempa_api import timing
from tempa_api.ttl_cache import TtlCache


class ClickHouseClient(Protocol):
    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]: ...


TENANT_ID = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
"""A tenant id as `services.lifecycle.TENANT_ID` allows it: a slug, so it is safe as a literal in the deletes;
checked anyway before one is written."""


TENANT_SETTING = "SQL_tempa_tenant"
"""ClickHouse custom setting the row policies on the telemetry tables compare each row's tenant with
(deploy/clickhouse/views.sql). The reader sees no rows at all without it."""


CLIENT_TIMEOUT = 30.0
"""Seconds tempa-api waits for ClickHouse."""
MAX_EXECUTION_SECONDS = 20
"""ClickHouse's own limit per query (`max_execution_time`), below CLIENT_TIMEOUT: a query the caller gave up
on is stopped in ClickHouse too instead of running on."""

HTTP = httpx.Client(
    timeout=CLIENT_TIMEOUT,
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=30),
)
"""One connection pool to ClickHouse for the whole process (httpx clients are thread-safe): keep-alive instead
of a new connection per query. httpx asks for gzip and decodes it."""


class ClickHouse:
    """A ClickHouse reader bound to one tenant: every query carries the tenant as `SQL_tempa_tenant`, so the
    row policies let only that tenant's rows through, whatever the SQL filters on (TEMPA-054)."""

    def __init__(self, url: str, user: str, password: str, database: str, *, tenant: str) -> None:
        if not tenant:
            raise ValueError("a ClickHouse reader is always bound to a tenant")
        self.url = url
        self.database = database
        self.tenant = tenant
        self.headers = {"X-ClickHouse-User": user, "X-ClickHouse-Key": password}

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        started = time.perf_counter()
        response = HTTP.post(
            self.url,
            params={
                "database": self.database,
                "default_format": "JSON",
                TENANT_SETTING: self.tenant,
                "max_execution_time": str(MAX_EXECUTION_SECONDS),
                "enable_http_compression": "1",
            }
            | {f"param_{k}": v for k, v in params.items()},
            content=sql,
            headers=self.headers,
        )
        response.raise_for_status()
        data: list[dict[str, Any]] = response.json()["data"]
        read_rows, read_bytes = timing.summary(response.headers.get("X-ClickHouse-Summary"))
        timing.record(
            timing.QueryTiming(timing.query_name(sql), time.perf_counter() - started, read_rows, read_bytes),
            self.tenant,
        )
        return data


CACHE_SECONDS = 60.0
"""How long the dashboards' ClickHouse results are reused: the overview and the KPIs, never the live work
board. The evidence report caches the whole report instead (`evidence_report.REPORT_CACHE`, #674)."""
CACHE_ENTRIES = 512

ResultCache = TtlCache[list[dict[str, Any]]]
"""The dashboards' cache of ClickHouse query results (rows)."""

RESULT_CACHE = ResultCache(CACHE_SECONDS, CACHE_ENTRIES)


class CachedClickHouse:
    """A reader whose results are reused for a short while, keyed by (tenant, SQL, parameters). `tenant` is
    the one the wrapped reader is bound to (its row policies)."""

    def __init__(self, inner: ClickHouseClient, tenant: str, cache: ResultCache) -> None:
        if not tenant:
            raise ValueError("a cached reader is always bound to a tenant")
        self.inner = inner
        self.tenant = tenant
        self.cache = cache

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        key = (self.tenant, sql, tuple(sorted(params.items())))
        rows = self.cache.get(key)
        if rows is None:
            rows = self.inner.query(sql, params)
            self.cache.put(key, rows)
        else:
            timing.record(timing.QueryTiming(timing.query_name(sql), 0.0, cached=True), self.tenant)
        return [dict(r) for r in rows]


def ch_array(values: list[str]) -> str:
    escaped = (v.replace("\\", "\\\\").replace("'", "\\'") for v in values)
    return "[" + ",".join(f"'{v}'" for v in escaped) + "]"


def ch_datetime(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


OTEL_TABLES = (
    "otel_logs",
    "otel_metrics_sum",
    "otel_metrics_gauge",
    "otel_metrics_histogram",
    "otel_metrics_exponential_histogram",
    "otel_metrics_summary",
)
"""The ClickHouse exporter's tables (deploy/clickhouse/views.sql); every row carries `tempa.tenant`."""
ROLLUP_TABLES = ("rollup_session_days", "rollup_decision_days", "rollup_ask_calls", "rollup_answer_calls")
"""The rollups the materialized views fill from those tables (#674, views.sql), with a `tenant` column. Last,
so a refused rollup delete never keeps the raw rows."""


class ClickHouseWriter:
    """The ClickHouse user that may delete from the telemetry tables (`TEMPA_CLICKHOUSE_WRITER_USER`): a
    deleted tenant's telemetry (TEMPA-055) and telemetry beyond a tenant's retention (TEMPA-285)."""

    def __init__(self, url: str, user: str, password: str, database: str) -> None:
        self.url = url
        self.database = database
        self.headers = {"X-ClickHouse-User": user, "X-ClickHouse-Key": password}

    def statements(self, tenant_id: str) -> list[str]:
        """`ALTER TABLE ... DELETE` on each otel_* table and rollup (ClickHouse mutations, which run in the
        background after the statements return)."""
        if not TENANT_ID.match(tenant_id):  # a slug, so it is safe as a literal; checked anyway
            raise ValueError(f"not a tenant id: {tenant_id!r}")
        return [
            f"ALTER TABLE {table} DELETE WHERE ResourceAttributes['tempa.tenant'] = '{tenant_id}'"
            for table in OTEL_TABLES
        ] + [f"ALTER TABLE {table} DELETE WHERE tenant = '{tenant_id}'" for table in ROLLUP_TABLES]

    def delete_tenant(self, tenant_id: str) -> None:
        for statement in self.statements(tenant_id):
            response = HTTP.post(
                self.url, params={"database": self.database}, content=statement, headers=self.headers
            )
            response.raise_for_status()

    def delete(self, statement: str) -> None:
        """A lightweight `DELETE FROM`: it returns once the delete is scheduled, the rows are masked in the
        background."""
        response = HTTP.post(
            self.url,
            params={"database": self.database, "lightweight_deletes_sync": "0"},
            content=statement,
            headers=self.headers,
            timeout=60,
        )
        response.raise_for_status()
