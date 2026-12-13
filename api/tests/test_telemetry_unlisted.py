"""Attributes ingest drops because the public page does not list them are counted per tenant (#648)."""

import logging

import pytest

from tempa_api.telemetry.unlisted import MAX_NAMES, OTHER, UnlistedAttributes

LOGGER = "tempa_api.telemetry.unlisted"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_names_are_counted_per_tenant() -> None:
    unlisted = UnlistedAttributes()
    unlisted.record("devleaps", {"new.field": 2})
    unlisted.record("devleaps", {"new.field": 1, "other_field": 4})
    unlisted.record("acme", {"new.field": 1})
    assert unlisted.of("devleaps") == {"new.field": 3, "other_field": 4}
    assert unlisted.of("acme") == {"new.field": 1}
    assert unlisted.of("nobody") == {}


def test_nothing_dropped_records_nothing(caplog: pytest.LogCaptureFixture) -> None:
    unlisted = UnlistedAttributes()
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        unlisted.record("devleaps", {})
    assert unlisted.of("devleaps") == {}
    assert caplog.records == []


def test_a_name_that_is_not_an_attribute_name_counts_as_other() -> None:
    """A key could carry text (a prompt fragment, a path): it is never kept, logged or counted by name."""
    unlisted = UnlistedAttributes()
    unlisted.record("devleaps", {"please refactor the billing module": 1, "x" * 101: 1, "": 1, "ok.name": 1})
    assert unlisted.of("devleaps") == {OTHER: 3, "ok.name": 1}


def test_a_tenant_counts_at_most_max_names_names() -> None:
    """A client sending random keys cannot grow the counter or the log line without bound."""
    unlisted = UnlistedAttributes()
    unlisted.record("devleaps", {f"field_{n}": 1 for n in range(MAX_NAMES + 10)})
    counts = unlisted.of("devleaps")
    assert len(counts) == MAX_NAMES + 1
    assert counts[OTHER] == 10
    unlisted.record("devleaps", {"field_0": 1, "yet_another": 1})
    assert unlisted.of("devleaps")["field_0"] == 2
    assert unlisted.of("devleaps")[OTHER] == 11


def test_one_line_per_tenant_at_most_once_a_minute(caplog: pytest.LogCaptureFixture) -> None:
    clock = Clock()
    unlisted = UnlistedAttributes(clock, log_every=60.0)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        unlisted.record("devleaps", {"new.field": 2})
        unlisted.record("devleaps", {"new.field": 1})
        unlisted.record("acme", {"other.field": 1})
        clock.now += 61
        unlisted.record("devleaps", {"new.field": 1})
    extras = [r.__dict__["unlisted_attributes"] for r in caplog.records]
    lines = [(extra["tenant"], extra["dropped"]) for extra in extras]
    assert lines == [
        ("devleaps", {"new.field": 2}),
        ("acme", {"other.field": 1}),
        # What was dropped since the last line: the one held back and this one.
        ("devleaps", {"new.field": 2}),
    ]
    assert "tenant=devleaps" in caplog.records[0].getMessage()
    assert "new.field=2" in caplog.records[0].getMessage()
