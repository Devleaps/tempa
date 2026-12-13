"""The ClickHouse reader's HTTP use and the dashboards' short-lived result cache, without a database."""

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tempa_api.telemetry_store.clickhouse import client as ch

SQL = "SELECT team FROM sessions_since(since = {from:DateTime} - INTERVAL 1 DAY)"
PARAMS = {"tenant": "acme", "from": "2026-11-01 00:00:00"}


class Rows:
    """A reader that answers with its own tenant's rows and counts the queries it got."""

    def __init__(self, tenant: str) -> None:
        self.tenant = tenant
        self.calls = 0

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        self.calls += 1
        return [{"team": f"team-of-{self.tenant}", "n": self.calls}]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_cache_answers_the_same_query_again_without_clickhouse() -> None:
    cache = ch.ResultCache(60, 10)
    inner = Rows("acme")
    reader = ch.CachedClickHouse(inner, "acme", cache)
    assert reader.query(SQL, PARAMS) == reader.query(SQL, PARAMS)
    assert inner.calls == 1
    reader.query(SQL, PARAMS | {"from": "2026-11-02 00:00:00"})
    assert inner.calls == 2


def test_the_cache_never_answers_one_tenant_with_another_tenants_rows() -> None:
    cache = ch.ResultCache(60, 10)
    acme, globex = Rows("acme"), Rows("globex")
    assert ch.CachedClickHouse(acme, "acme", cache).query(SQL, PARAMS) == [{"team": "team-of-acme", "n": 1}]
    # The same SQL and parameters (even the tenant parameter) for another tenant: its own reader answers.
    assert ch.CachedClickHouse(globex, "globex", cache).query(SQL, PARAMS) == [
        {"team": "team-of-globex", "n": 1}
    ]
    assert (acme.calls, globex.calls) == (1, 1)


def test_a_cached_reader_is_always_bound_to_a_tenant() -> None:
    with pytest.raises(ValueError, match="tenant"):
        ch.CachedClickHouse(Rows("acme"), "", ch.ResultCache(60, 10))


def test_cached_answers_expire() -> None:
    clock = Clock()
    cache = ch.ResultCache(60, 10, clock)
    inner = Rows("acme")
    reader = ch.CachedClickHouse(inner, "acme", cache)
    reader.query(SQL, PARAMS)
    clock.now += 59
    reader.query(SQL, PARAMS)
    assert inner.calls == 1
    clock.now += 2
    assert reader.query(SQL, PARAMS) == [{"team": "team-of-acme", "n": 2}]


def test_the_cache_holds_at_most_its_size() -> None:
    clock = Clock()
    cache = ch.ResultCache(60, 3, clock)
    for i in range(10):
        cache.put(("acme", SQL, i), [{"i": i}])
    assert [cache.get(("acme", SQL, i)) for i in range(10)] == [None] * 7 + [
        [{"i": 7}],
        [{"i": 8}],
        [{"i": 9}],
    ]


def test_a_caller_changing_its_rows_does_not_change_the_cached_ones() -> None:
    reader = ch.CachedClickHouse(Rows("acme"), "acme", ch.ResultCache(60, 10))
    reader.query(SQL, PARAMS)[0]["team"] = "changed"
    assert reader.query(SQL, PARAMS)[0]["team"] == "team-of-acme"


class Sessions(Rows):
    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        super().query(sql, params)
        return [{"session_id": f"s-{self.tenant}"}]


def test_the_cached_store_answers_again_from_the_dashboards_cache_per_tenant() -> None:
    ch.RESULT_CACHE.clear()
    readers = {"acme": Sessions("acme"), "globex": Sessions("globex")}
    store = ClickHouseStore(readers.__getitem__).cached()
    since = datetime(2026, 11, 1, tzinfo=UTC)
    assert store.live_sessions("acme", [("acme",)], since) == ["s-acme"]
    assert store.live_sessions("acme", [("acme",)], since) == ["s-acme"]
    assert store.live_sessions("globex", [("globex",)], since) == ["s-globex"]
    assert (readers["acme"].calls, readers["globex"].calls) == (1, 1)
    # The store itself, as the live work board uses it, always asks.
    ClickHouseStore(readers.__getitem__).live_sessions("acme", [("acme",)], since)
    assert readers["acme"].calls == 2


def test_the_reader_bounds_the_query_in_clickhouse_and_asks_for_compression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"team": "team-platform"}]})

    monkeypatch.setattr(ch, "HTTP", httpx.Client(transport=httpx.MockTransport(handle)))
    reader = ch.ClickHouse("http://clickhouse.example.com:8123", "reader", "pw", "tempa", tenant="acme")
    assert reader.query(SQL, PARAMS) == [{"team": "team-platform"}]
    params = seen[0].url.params
    assert params["SQL_tempa_tenant"] == "acme"
    assert int(params["max_execution_time"]) == ch.MAX_EXECUTION_SECONDS < ch.CLIENT_TIMEOUT
    assert params["enable_http_compression"] == "1"
    assert params["param_from"] == "2026-11-01 00:00:00"
    assert "gzip" in seen[0].headers["accept-encoding"]


def test_the_readers_share_one_connection_pool() -> None:
    assert isinstance(ch.HTTP, httpx.Client)
    assert ch.HTTP.timeout.read == ch.CLIENT_TIMEOUT
