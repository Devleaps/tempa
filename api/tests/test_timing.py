"""Server-Timing and the log line per ClickHouse query on the telemetry screens (#674)."""

import json
import logging
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tempa_api import timing
from tempa_api.telemetry_store.clickhouse import client as ch

SUMMARY = {"read_rows": "182340", "read_bytes": "9123456", "written_rows": "0", "elapsed_ns": "1200000"}


def test_a_query_is_named_by_its_sql_files_header() -> None:
    assert timing.query_name("-- kpi: active_use\n-- engine: clickhouse\nSELECT 1") == "active_use"
    assert timing.query_name("-- query: now\nSELECT 1") == "now"
    assert timing.query_name("SELECT 1 AS found FROM otel_logs") == "sql"


def test_the_clickhouse_summary_gives_the_rows_and_bytes_read() -> None:
    assert timing.summary(json.dumps(SUMMARY)) == (182340, 9123456)
    assert timing.summary(None) == (None, None)
    assert timing.summary("not json") == (None, None)
    assert timing.summary('{"read_rows": "x"}') == (None, None)
    assert timing.summary("[1]") == (None, None)


def test_the_header_lists_the_total_and_each_query() -> None:
    value = timing.header(
        0.8124,
        [
            timing.QueryTiming("active_use", 0.6402, 182340, 9123456),
            timing.QueryTiming("policy_decisions", 0.0, cached=True),
            timing.QueryTiming("sql", 0.01),
        ],
    )
    assert value == (
        "total;dur=812.4, "
        'ch1;dur=640.2;desc="active_use 182340 rows", '
        'ch2;dur=0.0;desc="policy_decisions cached", '
        'ch3;dur=10.0;desc="sql rows unknown"'
    )


def test_only_the_telemetry_routes_are_timed() -> None:
    for path in (
        "/v1/kpis/active_use",
        "/v1/overview",
        "/v1/work/now",
        "/v1/tenant/evidence-report",
        "/v1/guardrails",
    ):
        assert timing.timed(path), path
    for path in ("/v1/me", "/v1/kpisx", "/v1/tenant/settings", "/healthz"):
        assert not timing.timed(path), path


def test_the_query_lines_are_written_under_uvicorn() -> None:
    """uvicorn configures its own loggers only: the timing logger brings its own handler, once."""
    timing.install()
    timing.install()
    logger = logging.getLogger("tempa_api.timing")
    assert len(logger.handlers) == 1 and logger.isEnabledFor(logging.INFO)


def summarised(url: str, **_: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={"data": [{"team": "t", "week": "2026-11-23", "active_developers": "1", "sessions": "2"}]},
        headers={"X-ClickHouse-Summary": json.dumps(SUMMARY)},
        request=httpx.Request("POST", url),
    )


def test_the_reader_records_each_query_and_logs_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ch.HTTP, "post", summarised)
    reader = ch.ClickHouse("http://ch:8123", "tempa_reader", "pw", "tempa", tenant="acme")
    cached = ch.CachedClickHouse(reader, "acme", ch.ResultCache(60, 10))
    sql = "-- kpi: active_use\nSELECT 1"
    with caplog.at_level(logging.INFO, logger="tempa_api.timing"):
        cached.query(sql, {"tenant": "acme"})
        cached.query(sql, {"tenant": "acme"})
    lines = [r.getMessage() for r in caplog.records if r.name == "tempa_api.timing"]
    assert len(lines) == 2
    assert "clickhouse_query name=active_use" in lines[0]
    assert "read_rows=182340 read_bytes=9123456 cached=false tenant=acme" in lines[0]
    assert "cached=true" in lines[1]
    # Never the SQL text or its parameters.
    assert all("SELECT" not in line for line in lines)


def test_a_timed_route_answers_with_server_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    app.add_middleware(timing.ServerTimingMiddleware)
    reader = ch.ClickHouse("http://ch:8123", "tempa_reader", "pw", "tempa", tenant="acme")

    @app.get("/v1/kpis/demo")
    def demo() -> dict[str, str]:  # a sync route, as the KPI routes are: it runs in the thread pool
        reader.query("-- kpi: active_use\nSELECT 1", {})
        reader.query("-- query: now\nSELECT 1", {})
        return {"ok": "yes"}

    @app.get("/v1/me")
    def me() -> dict[str, str]:
        reader.query("-- kpi: active_use\nSELECT 1", {})
        return {"ok": "yes"}

    monkeypatch.setattr(ch.HTTP, "post", summarised)
    client = TestClient(app)
    response = client.get("/v1/kpis/demo")
    untimed = client.get("/v1/me")
    value = response.headers["server-timing"]
    assert value.startswith("total;dur=")
    assert (
        'desc="active_use 182340 rows"' in value and "ch2;dur=" in value and 'desc="now 182340 rows"' in value
    )
    assert "server-timing" not in untimed.headers
