"""Where Tempa's own screens read telemetry from (TEMPA-328): one interface, one method per question.

Ingest forwards the OTLP it accepts to the OTEL Collector (docs/telemetry.md); what the KPIs, the work board,
Guardrails, the evidence report, usage metering and the privacy jobs then ask of that telemetry goes through a
`TelemetryStore`. Nothing outside this package knows which database answers or speaks its SQL.

Every method takes the tenant, and a store answers with that tenant's rows only: the ClickHouse store binds
each query to the tenant (row policies, TEMPA-054) and filters on it as well. Scopes are node key paths; a row
counts when its node is a scope or inside one. Team is the lowest grain of the KPIs: pseudonyms only leave a
store where a screen names people under the visibility rule (the work board) or counts them.

The store is chosen by `TEMPA_TELEMETRY_STORE` (`stores.from_settings`); `clickhouse` is the default when
`TEMPA_CLICKHOUSE_URL` is set, and without a store the telemetry screens answer 503.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from tempa_api.auth.principal import Path
from tempa_api.telemetry.token import Retention
from tempa_api.telemetry_store.rows import (
    ActiveUseRow,
    AskRow,
    DayRecordsRow,
    DecisionRow,
    DeliveredRow,
    HarnessUseRow,
    ItemChangeRow,
    ItemEventRow,
    ItemRow,
    NowRow,
    PolicyDecisionRow,
    SessionTotalsRow,
    TeamActiveRow,
)

__all__ = [
    "ActiveUseRow",
    "AskRow",
    "DayRecordsRow",
    "DecisionRow",
    "DeliveredRow",
    "HarnessUseRow",
    "ItemChangeRow",
    "ItemEventRow",
    "ItemRow",
    "Limit",
    "NowRow",
    "PolicyDecisionRow",
    "SessionTotalsRow",
    "StoreUnavailable",
    "TeamActiveRow",
    "TelemetryStore",
]


class StoreUnavailable(Exception):
    """The store did not answer (down, refused, timed out). `status` is its HTTP status where it has one.
    The message is for the log only: it can name an internal address."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Limit:
    """Rows of one telemetry table of a store (of one retention kind, for a rollup) that may be `days` days
    old. `table` and `column` are the store's own; `label` names it in the purge's outcome and audit entry."""

    table: str
    column: str
    days: int
    retention_kind: str | None = None
    """A rollup's rows of this retention kind; None for a table whose rows carry no kind."""

    @property
    def label(self) -> str:
        return f"{self.table}.{self.retention_kind}" if self.retention_kind else self.table


class TelemetryStore(Protocol):
    """The questions Tempa asks of its telemetry. Raises `StoreUnavailable` when the store does not answer."""

    kind: str
    """`clickhouse` or `postgres`."""
    can_delete: bool
    """Whether this store may delete telemetry (the retention purge and a deleted tenant's telemetry)."""

    def cached(self) -> "TelemetryStore":
        """The same store, answering the dashboards' repeated questions from a short-lived cache (a minute,
        per tenant). Never for the live work board."""
        ...

    def probe(self) -> dict[str, Any]:
        """Whether the store answers: {configured, reachable, error}. Never raises."""
        ...

    # --- the KPIs -------------------------------------------------------------------------------------------

    def active_use(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[ActiveUseRow]:
        """Developers with a session per team and week in [start, end), one harness or all of them. A session
        counts in the week of its first activity from a day before `start` on."""
        ...

    def policy_decisions(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[PolicyDecisionRow]:
        """Tempa's decisions in [start, end) per team, policy and decision."""
        ...

    def harness_use(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, harness: str | None = None
    ) -> list[HarnessUseRow]:
        """Sessions, prompts, tokens, cost, Tempa's decisions and Copilot's AI units per team and harness."""
        ...

    def active_developers(self, tenant: str, start: datetime, end: datetime) -> list[TeamActiveRow]:
        """Developers with a session in [start, end) per team, in the whole tenant."""
        ...

    # --- the work board -------------------------------------------------------------------------------------

    def work_now(
        self, tenant: str, scopes: Sequence[Path], since: datetime, window: datetime, history: datetime
    ) -> list[NowRow]:
        """Sessions with activity since `since`, the latest first (500 at most), with their work item and step
        since `window` and their totals since `history`."""
        ...

    def live_sessions(self, tenant: str, scopes: Sequence[Path], since: datetime) -> list[str]:
        """The sessions with activity since `since`."""
        ...

    def policy_sessions(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, policy: str
    ) -> list[str]:
        """The sessions in which `policy` (`(none)`: no policy) made a decision of Tempa's in [start, end)."""
        ...

    def work_items(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[ItemRow]:
        """Work items with events in [start, end) not delivered before `start`, looked back to `window`."""
        ...

    def work_delivered(
        self, tenant: str, scopes: Sequence[Path], start: datetime, end: datetime, window: datetime
    ) -> list[DeliveredRow]:
        """Work items first delivered in [start, end), looked back to `window`."""
        ...

    def session_totals(
        self, tenant: str, sessions: Sequence[str], history: datetime
    ) -> list[SessionTotalsRow]:
        """Cost, tokens and harness of whole sessions, added up since `history`."""
        ...

    def item_changes(
        self, tenant: str, scopes: Sequence[Path], key: str, since: datetime
    ) -> list[ItemChangeRow]:
        """Every work item switch since `since` of the sessions that worked on `key`, per session in order."""
        ...

    def item_events(
        self, tenant: str, scopes: Sequence[Path], sessions: Sequence[str], since: datetime
    ) -> list[ItemEventRow]:
        """Every event of `sessions` since `since`, oldest first (5001 at most)."""
        ...

    # --- Guardrails -----------------------------------------------------------------------------------------

    def asks(
        self,
        tenant: str,
        scopes: Sequence[Path],
        previous: datetime,
        start: datetime,
        end: datetime,
        harness: str | None,
        limit: int,
    ) -> list[AskRow]:
        """Tempa's asks per rule and command shape in [start, end) and in [previous, start), with the
        harness's answers; the most asked first."""
        ...

    def own_decisions(
        self, tenant: str, user_hash: str, start: datetime, end: datetime, limit: int
    ) -> list[DecisionRow]:
        """One person's denies and asks in [start, end), the newest first."""
        ...

    # --- usage metering -------------------------------------------------------------------------------------

    def records_by_day(self, tenant: str, first: date, last: date) -> list[DayRecordsRow]:
        """Telemetry records and the people behind them per day from `first` to `last` (UTC days)."""
        ...

    # --- privacy: retention and deletion --------------------------------------------------------------------

    def retention_limits(self, retention: Retention) -> list[Limit]:
        """Every table of the store with the days its rows may be kept under `retention`."""
        ...

    def has_older(self, tenant: str, limit: Limit) -> bool:
        """Whether the tenant has a row in `limit.table` older than `limit.days` days."""
        ...

    def delete_older(self, tenant: str, limit: Limit) -> None:
        """Delete the tenant's rows in `limit.table` older than `limit.days` days."""
        ...

    def delete_tenant(self, tenant: str) -> None:
        """Delete every telemetry row of the tenant."""
        ...

    def expire(self) -> int:
        """Remove what is past the retention stamped on it at ingest, for every tenant; returns how many day
        partitions went. ClickHouse's TTLs do this themselves (0)."""
        ...
