"""PyPI lookups are remembered: a `uv add` decision must fit the CLI's budget for /v1/decide (1 s), and a
fresh download of a package's whole release history took ~700 ms of it on dev."""

from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from policy.evaluation import rego
from policy.evaluation.rego import PyPILookupError, RegoEvaluator

RELEASES = {
    "releases": {
        "0.1.0": [{"upload_time_iso_8601": "2019-03-01T10:00:00.000000Z"}],
        "1.0.0": [{"upload_time_iso_8601": "2021-06-01T10:00:00.000000Z"}],
        "0.0.1": [],
    }
}

Handler = Callable[[httpx.Request], httpx.Response]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(rego, "_monotonic", clock)
    return clock


@pytest.fixture
def pypi(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Handler], list[str]]]:
    """Routes PyPI lookups to a handler; returns the list of URLs PyPI was asked for."""

    def use(handler: Handler) -> list[str]:
        asked: list[str] = []

        def counted(request: httpx.Request) -> httpx.Response:
            asked.append(str(request.url))
            return handler(request)

        client = httpx.Client(transport=httpx.MockTransport(counted), follow_redirects=True)
        monkeypatch.setattr(rego, "_pypi_get", client.get)
        return asked

    rego.clear_pypi_cache()
    yield use
    rego.clear_pypi_cache()


def found(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=RELEASES, request=request)


def missing(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, request=request)


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route to pypi.org", request=request)


def test_a_package_is_looked_up_on_pypi_once(pypi: Any, clock: Clock) -> None:
    asked = pypi(found)
    first = RegoEvaluator()._fetch_pypi_metadata("httpx")
    again = RegoEvaluator()._fetch_pypi_metadata("httpx")
    assert asked == ["https://pypi.org/pypi/httpx/json"]
    assert first == again
    assert first is not None
    assert first["first_version"] == "0.1.0"
    assert first["first_upload_date"] == "2019-03-01T10:00:00+00:00"


def test_names_that_differ_only_in_case_share_the_lookup(pypi: Any, clock: Clock) -> None:
    asked = pypi(found)
    RegoEvaluator()._fetch_pypi_metadata("Django")
    RegoEvaluator()._fetch_pypi_metadata("django")
    assert len(asked) == 1


def test_a_known_package_is_looked_up_again_after_a_day(pypi: Any, clock: Clock) -> None:
    asked = pypi(found)
    RegoEvaluator()._fetch_pypi_metadata("httpx")
    clock.now += rego.PYPI_FOUND_TTL_S + 1
    RegoEvaluator()._fetch_pypi_metadata("httpx")
    assert len(asked) == 2


def test_a_package_pypi_does_not_know_is_remembered_only_briefly(pypi: Any, clock: Clock) -> None:
    asked = pypi(missing)
    assert RegoEvaluator()._fetch_pypi_metadata("no-such-package") is None
    assert RegoEvaluator()._fetch_pypi_metadata("no-such-package") is None
    assert len(asked) == 1
    clock.now += rego.PYPI_MISSING_TTL_S + 1
    RegoEvaluator()._fetch_pypi_metadata("no-such-package")
    assert len(asked) == 2


def test_a_failed_lookup_is_not_remembered(pypi: Any, clock: Clock) -> None:
    pypi(unreachable)
    with pytest.raises(PyPILookupError):
        RegoEvaluator()._fetch_pypi_metadata("httpx")
    asked = pypi(found)
    assert RegoEvaluator()._fetch_pypi_metadata("httpx") is not None
    assert len(asked) == 1


def test_the_cache_forgets_the_least_recently_used_package_when_full(
    pypi: Any, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rego, "_pypi_cache", rego.PyPICache(size=2))
    asked = pypi(found)
    for name in ("a", "b", "a", "c", "a", "b"):
        RegoEvaluator()._fetch_pypi_metadata(name)
    # a, b, (a cached), c evicts b, (a cached), b again
    assert [url.split("/")[-2] for url in asked] == ["a", "b", "c", "b"]
