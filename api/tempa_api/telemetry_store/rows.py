"""What a telemetry store answers: one row type per question, the same for every store (TEMPA-328).

Counts are `int` and money and tokens `float`. Times are text in UTC as `YYYY-MM-DD HH:MM:SS` (with
`.ffffff` where a question says so), the way the screens compare and show them; a time that is missing (a
session without a work item) is the empty string. Lists of ids come back without a defined order. Nothing here
holds a name: people are pseudonyms (`user_hash`), which only leave the store to be counted or matched.
"""

from typing import TypedDict

# --- the KPIs (docs/kpis.md) --------------------------------------------------------------------------------


class ActiveUseRow(TypedDict):
    """Developers with a harness session per team and week (the Monday, `YYYY-MM-DD`)."""

    team: str
    week: str
    active_developers: int
    sessions: int


class PolicyDecisionRow(TypedDict):
    """Tempa's decisions per team, policy (`(none)`: the default decision) and decision."""

    team: str
    policy_id: str
    decision: str
    decisions: int


class HarnessUseRow(TypedDict):
    """Adoption, Tempa's decisions and cost per team and harness."""

    team: str
    harness: str
    active_developers: int
    sessions: int
    prompts: int
    tokens: float
    cost_usd: float
    policy_denials: int
    decisions_allow: int
    decisions_ask: int
    decisions_deny: int
    agent_turns: int
    nano_aiu: int


class TeamActiveRow(TypedDict):
    """Developers with a harness session per team (a partner's overview of a client)."""

    team: str
    active_developers: int


# --- the work board (docs/work-board.md) --------------------------------------------------------------------


class NowRow(TypedDict):
    """A live session with its latest work item and step."""

    session_id: str
    team: str
    node: str
    node_path: str
    user_hash: str
    started_at: str
    last_seen_at: str
    prompts: int
    tool_calls: int
    cost_usd: float
    harness: str
    key: str
    url: str
    title: str
    tracker: str
    branch: str
    cleared: bool
    item_at: str
    step: str
    sub_step: str
    step_at: str
    work_board: str


Person = tuple[str, str, str]
"""(pseudonym, the row's work board stamp, node) of someone on a work item."""


class ItemRow(TypedDict):
    """A work item of the kanban view."""

    key: str
    item_url: str
    item_title: str
    item_tracker: str
    item_team: str
    first_at: str
    last_at: str
    latest_step: str
    latest_sub_step: str
    step_at: str
    delivered_at: str
    session_ids: list[str]
    people: list[Person]


class DeliveredRow(TypedDict):
    """A work item first delivered in the period, with its step changes (at, step, sub step) up to then."""

    key: str
    url: str
    title: str
    tracker: str
    team: str
    first_at: str
    delivered_at: str
    session_ids: list[str]
    people: list[Person]
    steps: list[tuple[str, str, str]]


class SessionTotalsRow(TypedDict):
    session_id: str
    cost_usd: float
    tokens: float
    harness: str


class ItemChangeRow(TypedDict):
    """A session switching to a work item (or clearing it)."""

    session_id: str
    at: str
    item_key: str
    cleared: bool


class ItemEventRow(TypedDict):
    """One event of a work item's log, with the attributes the log shows (text as recorded, '' without)."""

    at: str
    session_id: str
    event: str
    user_hash: str
    work_board: str
    node: str
    team: str
    profile_version: str
    tool: str
    verdict: str
    origin_source: str
    policies: str
    step_id: str
    sub_step_id: str
    item_key: str
    item_url: str
    item_title: str
    item_tracker: str
    success: str
    duration_ms: str
    model: str
    cost_usd: str
    status_code: str


# --- Guardrails: the asks report and My decisions -----------------------------------------------------------


class AskRow(TypedDict):
    """Tempa's asks of one rule (the sorted policy ids) and command shape, in the period and before it."""

    policies: list[str]
    command_shape: str
    tool_name: str
    asks: int
    previous_asks: int
    approved: int
    rejected: int
    abandoned: int
    pending: int
    developers: int
    approving_developers: int
    teams: int


class DecisionRow(TypedDict):
    """One of a person's own denies and asks. `at` has microseconds: it is part of the decision's id."""

    at: str
    session_id: str
    node: str
    team: str
    harness: str
    tool_name: str
    decision: str
    policy_ids: list[str]
    reason: str
    user_hash: str


# --- usage metering -----------------------------------------------------------------------------------------


class DayRecordsRow(TypedDict):
    """Telemetry records (log records, spans, metric points) of one tenant on one day (`YYYY-MM-DD`, UTC),
    and the pseudonyms behind them."""

    day: str
    records: int
    people: list[str]
