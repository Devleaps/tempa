"""Attributes ingest dropped because the public page does not list them (#648), counted per tenant.

Only an attribute's name is counted, never its value, so a field a new harness version sends is noticed
before anyone decides to list it. The counts stay small: a name that does not look like an attribute name
(it could carry text), and every name past a tenant's first `MAX_NAMES`, counts as `OTHER`. One warning line
per tenant at most once a `log_every` says what was dropped since its last line; a tenant's names held back
are logged with its next drop after that. The counts since the process started are in `of`; they reset with
the process, like the rate limit refusals.
"""

import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Annotated

from fastapi import Depends, Request

log = logging.getLogger(__name__)

MAX_NAMES = 50
OTHER = "(other)"
NAME = re.compile(r"[A-Za-z0-9_.\-]{1,100}")


class UnlistedAttributes:
    """Thread-safe; one per process (`create_app` makes it)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, *, log_every: float = 60.0) -> None:
        self._clock = clock
        self._log_every = log_every
        self._lock = threading.Lock()
        self._counts: dict[str, Counter[str]] = {}
        self._pending: dict[str, Counter[str]] = {}
        self._logged_at: dict[str, float] = {}

    def record(self, tenant: str, dropped: Mapping[str, int]) -> None:
        """Count one request's dropped attribute names (name to how often) for its tenant."""
        if not dropped:
            return
        now = self._clock()
        report: dict[str, int] | None = None
        with self._lock:
            counts = self._counts.setdefault(tenant, Counter())
            pending = self._pending.setdefault(tenant, Counter())
            for name, n in dropped.items():
                label = _label(counts, name)
                counts[label] += n
                pending[label] += n
            last = self._logged_at.get(tenant)
            if last is None or now - last >= self._log_every:
                report = dict(sorted(pending.items()))
                pending.clear()
                self._logged_at[tenant] = now
        if report:
            log_dropped(tenant, report)

    def of(self, tenant: str) -> dict[str, int]:
        """A tenant's dropped attribute names and how often, since the process started."""
        with self._lock:
            return dict(self._counts.get(tenant, Counter()))


def _label(counts: Counter[str], name: str) -> str:
    if not NAME.fullmatch(name):
        return OTHER
    if name in counts or len(counts) - (OTHER in counts) < MAX_NAMES:
        return name
    return OTHER


def log_dropped(tenant: str, dropped: Mapping[str, int]) -> None:
    """One structured line: the tenant and the dropped names with their counts. No values, no device."""
    log.warning(
        "telemetry ingest dropped attributes the public page does not list: tenant=%s dropped=%s",
        tenant,
        ",".join(f"{name}={n}" for name, n in dropped.items()),
        extra={"unlisted_attributes": {"tenant": tenant, "dropped": dict(dropped)}},
    )


def get_unlisted_attributes(request: Request) -> UnlistedAttributes:
    """The app's counter, one per process."""
    unlisted: UnlistedAttributes = request.app.state.unlisted_attributes
    return unlisted


UnlistedAttributesDep = Annotated[UnlistedAttributes, Depends(get_unlisted_attributes)]
