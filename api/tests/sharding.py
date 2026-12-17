"""Splitting the suite over CI shards (TEMPA_TEST_SHARD=<i>/<n>, see .github/workflows/ci.yml).

Whole files go to one shard, so a file's module-scoped fixtures are made once. Files are packed by their time,
the slowest first onto the shard with the least so far. The times are recorded in durations.json:

    TEMPA_TEST_DURATIONS=tests/durations.json uv run pytest -q

A file that is not in it (a new one) is estimated from its tests: one that touches the database (the `db`
fixture, directly or through `app`, `client` or `published`) costs DB_SECONDS, a pure one PURE_SECONDS.
Outdated times only make the shards less even, never drop or repeat a test, and every shard computes the same
split from the same files.
"""

import json
from collections.abc import Mapping
from pathlib import Path

DURATIONS = Path(__file__).parent / "durations.json"
DB_SECONDS = 0.12
PURE_SECONDS = 0.005


def parse_shard(value: str) -> tuple[int, int]:
    """`"2/8"` → (1, 8): the zero-based index and the number of shards."""
    index, _, total = value.partition("/")
    number, count = int(index), int(total)
    if not 1 <= number <= count:
        raise ValueError(f"TEMPA_TEST_SHARD must be <i>/<n> with 1 <= i <= n, got {value!r}")
    return number - 1, count


def recorded_durations(path: Path = DURATIONS) -> dict[str, float]:
    return json.loads(path.read_text()) if path.exists() else {}


def file_seconds(tests: Mapping[str, tuple[int, int]], durations: Mapping[str, float]) -> dict[str, float]:
    """Each file's time: recorded, or estimated from its (database, pure) test counts."""
    return {
        name: durations.get(name, db * DB_SECONDS + pure * PURE_SECONDS) for name, (db, pure) in tests.items()
    }


def assign(weights: Mapping[str, float], shards: int) -> dict[str, int]:
    """Each file's shard (zero-based): heaviest first, onto the lightest shard (lowest index on a tie)."""
    loads = [0.0] * shards
    placed: dict[str, int] = {}
    for name in sorted(weights, key=lambda n: (-weights[n], n)):
        shard = min(range(shards), key=lambda s: (loads[s], s))
        placed[name] = shard
        loads[shard] += weights[name]
    return placed
