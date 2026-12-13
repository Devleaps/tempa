from pathlib import Path

import pytest

from tests.sharding import DB_SECONDS, PURE_SECONDS, assign, file_seconds, parse_shard, recorded_durations


def test_a_shard_is_one_based_in_the_variable_and_zero_based_in_code() -> None:
    assert parse_shard("1/6") == (0, 6)
    assert parse_shard("6/6") == (5, 6)


@pytest.mark.parametrize("value", ["0/6", "7/6", "1", "a/b", "1/0"])
def test_a_shard_outside_the_range_is_refused(value: str) -> None:
    with pytest.raises(ValueError):
        parse_shard(value)


def test_every_file_lands_on_exactly_one_shard_and_the_loads_balance() -> None:
    weights = {f"tests/test_{i}.py": w for i, w in enumerate([100, 80, 60, 40, 30, 20, 10, 5, 5, 1])}
    placed = assign(weights, 3)
    assert placed.keys() == weights.keys()
    loads = [sum(w for name, w in weights.items() if placed[name] == s) for s in range(3)]
    assert sum(loads) == sum(weights.values())
    assert max(loads) - min(loads) <= max(weights.values()) // 2


def test_the_split_is_the_same_whatever_the_order_of_the_files() -> None:
    weights = {"b.py": 3, "a.py": 3, "c.py": 1}
    assert assign(weights, 2) == assign(dict(reversed(weights.items())), 2)


def test_more_shards_than_files_leaves_some_empty() -> None:
    assert sorted(assign({"a.py": 1, "b.py": 1}, 4).values()) == [0, 1]


def test_a_recorded_time_wins_and_a_new_file_is_estimated_from_its_tests() -> None:
    seconds = file_seconds({"old.py": (3, 1), "new.py": (2, 10)}, {"old.py": 7.5, "gone.py": 1.0})
    assert seconds == {"old.py": 7.5, "new.py": 2 * DB_SECONDS + 10 * PURE_SECONDS}


def test_without_a_durations_file_every_file_is_estimated(tmp_path: Path) -> None:
    assert recorded_durations(tmp_path / "durations.json") == {}


def test_the_committed_durations_name_test_files() -> None:
    durations = recorded_durations()
    assert durations, "tests/durations.json is missing: record it (see tests/sharding.py)"
    assert all(name.endswith(".py") and seconds >= 0 for name, seconds in durations.items())
