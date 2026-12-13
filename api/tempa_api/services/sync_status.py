"""The config sync loop's last result per tenant, in this process (TEMPA-057, the operator's health view).

The catch-up loop and the webhook's background ingest (`routes/config.py`) record every run here: when it
ran, what came of it and the error, if any. It lives in the process like the rate limiter's counters, so with
several replicas each one knows its own runs (the health view labels it with the replica). What was published
is in Postgres (`config_versions`); this is about whether the loop itself works.
"""

import re
import socket
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal

Outcome = Literal["ingested", "up_to_date", "skipped", "error"]
Trigger = Literal["catch_up", "webhook", "manual"]
"""The catch-up loop, a webhook, or a platform owner's "sync now" (TEMPA-079)."""

REPLICA = socket.gethostname()
"""This process's replica: the pod name in the cluster."""


@dataclass(frozen=True)
class SyncRun:
    tenant: str
    at: datetime
    trigger: Trigger
    outcome: Outcome
    version: str | None = None
    """The config version the run ingested (its sha), if any."""
    status: str | None = None
    """That version's status: live, invalid, ..."""
    error: str | None = None
    """Why the run failed: the exception's type and message, at most 300 characters."""

    def json(self) -> dict[str, Any]:
        return asdict(self) | {"at": self.at.isoformat()}


class SyncTracker:
    """The last run and the last failed run per tenant. Thread-safe; one per process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict[str, SyncRun] = {}
        self._last_error: dict[str, SyncRun] = {}

    def record(self, run: SyncRun) -> None:
        with self._lock:
            self._last[run.tenant] = run
            if run.outcome == "error":
                self._last_error[run.tenant] = run

    def of(self, tenant: str) -> dict[str, Any] | None:
        """The tenant's last run and last error in this process, or None when it never ran here."""
        with self._lock:
            last, error = self._last.get(tenant), self._last_error.get(tenant)
        if last is None:
            return None
        return {"replica": REPLICA, "last_run": last.json(), "last_error": error.json() if error else None}

    def tenants(self) -> list[str]:
        with self._lock:
            return sorted(self._last)

    def clear(self) -> None:
        with self._lock:
            self._last.clear()
            self._last_error.clear()


def failure(exc: BaseException) -> str:
    """The exception for operators, without query strings (a GitHub download URL can carry a token)."""
    return re.sub(r"\?\S*", "?…", f"{type(exc).__name__}: {exc}")[:300]


def now() -> datetime:
    return datetime.now(UTC)


TRACKER = SyncTracker()
