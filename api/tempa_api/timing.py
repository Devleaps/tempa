"""Where a telemetry screen's time goes (#674): `Server-Timing` and a log line per ClickHouse query.

The KPI, overview, work board, evidence and guardrails routes read ClickHouse. `ServerTimingMiddleware` gives
each of their requests a list in a context variable; the ClickHouse store's reader (`ClickHouse`) adds every
query to it with its wall time and the rows and bytes ClickHouse read (its `X-ClickHouse-Summary` header), and
the cached reader adds the queries it answered from its cache. The answer then carries

    Server-Timing: total;dur=812.4, ch1;dur=640.2;desc="active_use 182340 rows", ch2;dur=0.0;desc="now cached"

which the browser's network panel shows and tempa-web logs. Each query also gets one log line (logger
`tempa_api.timing`, INFO) with the same numbers, the tenant and the route. Only the query's name (the
`-- kpi:` or `-- query:` header of its SQL file) and counts leave: no SQL, no parameters, no pseudonyms.

A thread pool inside a route (the overview's) copies the request's context into its workers
(`contextvars.copy_context`), so their queries are counted too.
"""

import json
import logging
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass

from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger(__name__)

TIMED_PREFIXES = ("/v1/kpis", "/v1/overview", "/v1/work", "/v1/tenant/evidence-report", "/v1/guardrails")
"""The routes behind the telemetry screens (Insights, the work board, the evidence report, Guardrails)."""

_NAME = re.compile(r"^-- (?:kpi|query): ([\w.-]+)$", re.M)


@dataclass(frozen=True)
class QueryTiming:
    name: str
    seconds: float
    read_rows: int | None = None
    read_bytes: int | None = None
    cached: bool = False


_timings: ContextVar[list[QueryTiming] | None] = ContextVar("tempa_query_timings", default=None)
_route: ContextVar[str] = ContextVar("tempa_timed_route", default="")


def query_name(sql: str) -> str:
    """The name in a query's `-- kpi: name` or `-- query: name` header; `sql` for inline SQL."""
    found = _NAME.search(sql)
    return found.group(1) if found else "sql"


def summary(header: str | None) -> tuple[int | None, int | None]:
    """(read_rows, read_bytes) from ClickHouse's `X-ClickHouse-Summary` header; None for what it lacks."""
    if not header:
        return None, None
    try:
        values = json.loads(header)
    except ValueError:
        return None, None
    if not isinstance(values, dict):
        return None, None

    def number(key: str) -> int | None:
        try:
            return int(values[key])
        except (KeyError, TypeError, ValueError):
            return None

    return number("read_rows"), number("read_bytes")


def install() -> None:
    """Once per process: the query lines at INFO on stderr. uvicorn configures its own loggers only, so
    without a handler of its own an INFO line of `tempa_api.timing` would never be written."""
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s %(message)s"))
        log.addHandler(handler)
    log.setLevel(logging.INFO)


def record(entry: QueryTiming, tenant: str) -> None:
    """Add a query to the current request's timings (if it is timed) and log it."""
    timings = _timings.get()
    if timings is not None:
        timings.append(entry)
    log.info(
        "clickhouse_query name=%s ms=%.1f read_rows=%s read_bytes=%s cached=%s tenant=%s route=%s",
        entry.name,
        entry.seconds * 1000,
        entry.read_rows if entry.read_rows is not None else "-",
        entry.read_bytes if entry.read_bytes is not None else "-",
        str(entry.cached).lower(),
        tenant,
        _route.get() or "-",
    )


def header(total_seconds: float, timings: list[QueryTiming]) -> str:
    """The `Server-Timing` value: the whole answer, then each query in the order it finished. Pure."""
    parts = [f"total;dur={total_seconds * 1000:.1f}"]
    for n, t in enumerate(timings, start=1):
        detail = (
            "cached" if t.cached else f"{t.read_rows} rows" if t.read_rows is not None else "rows unknown"
        )
        parts.append(f'ch{n};dur={t.seconds * 1000:.1f};desc="{t.name} {detail}"')
    return ", ".join(parts)


def timed(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in TIMED_PREFIXES)


class ServerTimingMiddleware:
    """Collects the ClickHouse queries of a timed route and adds `Server-Timing` to its answer (pure ASGI)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not timed(str(scope.get("path", ""))):
            await self.app(scope, receive, send)
            return
        timings: list[QueryTiming] = []
        token = _timings.set(timings)
        route = _route.set(str(scope.get("path", "")))
        started = time.perf_counter()

        async def send_with_timing(message: Message) -> None:
            if message["type"] == "http.response.start":
                value = header(time.perf_counter() - started, timings)
                message = {
                    **message,
                    "headers": [*message.get("headers", []), (b"server-timing", value.encode())],
                }
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            _timings.reset(token)
            _route.reset(route)
