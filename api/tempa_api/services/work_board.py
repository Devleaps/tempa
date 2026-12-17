"""The live work board (TEMPA-E2): who works on what, in which step, and what was delivered.

Telemetry only holds pseudonyms (`tempa.user`). Rows stamped `tempa.work_board = named` came from a node that
was allowed to show names when the row was recorded (TEMPA-035). A row gets a name only when it is stamped
`named` **and** its node is still `named` in the live config, so turning a node back to `team` hides names at
once. A viewer always sees their own rows by name. The API never returns a pseudonym.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Path, Principal
from tempa_api.config import Settings
from tempa_api.db.models import User
from tempa_api.profile import UserContext, resolve, work_board_visibility
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry_store import DeliveredRow, ItemRow, SessionTotalsRow, TelemetryStore
from tempa_config.model import DEFAULT_STEPS, ConfigModel

ONLINE_WITHIN = timedelta(minutes=5)
"""A session is online when its last event is at most this old."""
CONTEXT_WINDOW = timedelta(days=2)
"""How far back the work item and step of a live session are looked up."""
ITEM_HISTORY = timedelta(days=30)
"""How far before the period an item's first event, steps and first delivery are looked up (the kanban view
and the delivered items), and how far back their sessions' cost and tokens are added up."""
SESSION_HISTORY = ITEM_HISTORY
"""How far back a live session's started_at, prompts, tool calls and cost are added up: whole sessions, unless
a session (resumed) is older than this. A bound, so the store reads these days only, not the whole
retention."""
ITEM_LOG_HISTORY = timedelta(days=90)
"""How far back the work item log looks for the sessions on an item: the default events retention, so a
tenant that keeps events longer does not have its whole history read for one item."""


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    email: str


def people_for(
    session: Session, settings: Settings, tenant_id: str, pseudonyms: set[str]
) -> dict[str, Person]:
    """Pseudonym → person for the `pseudonyms` of users of the tenant. Call only for `named` rows."""
    if not pseudonyms or settings.telemetry_pseudonym_secret is None:
        return {}
    salt = tenant_salt(settings.telemetry_pseudonym_secret.get_secret_value(), tenant_id)
    found: dict[str, Person] = {}
    for user in session.scalars(select(User).where(User.tenant_id == tenant_id)):
        pseudonym = pseudonymise(salt, str(user.id))
        if pseudonym in pseudonyms:
            found[pseudonym] = Person(id=str(user.id), name=user.name or user.email, email=user.email)
    return found


def own_pseudonym(settings: Settings, principal: Principal) -> str | None:
    if settings.telemetry_pseudonym_secret is None:
        return None
    salt = tenant_salt(settings.telemetry_pseudonym_secret.get_secret_value(), principal.tenant_id)
    return pseudonymise(salt, str(principal.user_id))


@dataclass
class Namer:
    """Names for pseudonyms under the visibility rule. One per request."""

    session: Session
    settings: Settings
    principal: Principal
    model: ConfigModel | None
    version: str
    now: datetime

    def __post_init__(self) -> None:
        self.own = own_pseudonym(self.settings, self.principal)
        self._visibility: dict[str, str] = {}
        self._people: dict[str, Person] = {}

    def node_named(self, node: str) -> bool:
        if node not in self._visibility:
            named = False
            if self.model is not None and node in self.model.nodes:
                resolution = resolve(
                    self.model,
                    version=self.version,
                    user=UserContext(),
                    repo=None,
                    now=self.now,
                    node_id=node,
                )
                named = work_board_visibility(resolution.profile) == "named"
            self._visibility[node] = "named" if named else "team"
        return self._visibility[node] == "named"

    def load(self, rows: Sequence[tuple[str, str, str]]) -> None:
        """Look up the people of (pseudonym, stamp, node) rows that may be named."""
        wanted = {h for h, stamp, node in rows if h and stamp == "named" and self.node_named(node)}
        self._people = people_for(self.session, self.settings, self.principal.tenant_id, wanted - {self.own})

    def person(self, user_hash: str, stamp: str, node: str) -> dict[str, Any] | None:
        if user_hash and user_hash == self.own:
            return {"name": self.principal.name or self.principal.email, "you": True}
        if stamp == "named" and self.node_named(node) and user_hash in self._people:
            return {"name": self._people[user_hash].name, "you": False}
        return None


def _time(value: str) -> str | None:
    """A store's UTC time as ISO; a missing one (empty, or ClickHouse's zero date of a missing LEFT JOIN
    row) as None."""
    if not value or value.startswith("1970-01-01"):
        return None
    return datetime.fromisoformat(value).replace(tzinfo=UTC).isoformat()


def policy_sessions(
    store: TelemetryStore,
    tenant: str,
    scopes: Sequence[Path],
    period: tuple[datetime, datetime],
    policy: str,
) -> set[str]:
    """The sessions in scope where `policy` decided a tool call in the period: the board's policy filter."""
    return set(store.policy_sessions(tenant, scopes, period[0], period[1], policy))


def _with_policy[R: (ItemRow, DeliveredRow)](
    rows: list[R],
    store: TelemetryStore,
    namer: Namer,
    scopes: Sequence[Path],
    period: tuple[datetime, datetime],
    policy: str | None,
) -> list[R]:
    """Only the rows with a session in which `policy` decided in the period (TEMPA-274); all without one."""
    if not policy or not rows:
        return rows
    sessions = policy_sessions(store, namer.principal.tenant_id, scopes, period, policy)
    return [r for r in rows if sessions.intersection(r["session_ids"])]


def _item(key: str, url: str, title: str, tracker: str) -> dict[str, str | None]:
    return {"key": key or None, "url": url or None, "title": title or None, "tracker": tracker or None}


def now_rows(
    store: TelemetryStore, namer: Namer, scopes: Sequence[Path], *, own_only: bool
) -> list[dict[str, Any]]:
    """Sessions active within ONLINE_WITHIN, with work item and step; only the viewer's if `own_only`."""
    rows = store.work_now(
        namer.principal.tenant_id,
        scopes,
        since=namer.now - ONLINE_WITHIN,
        window=namer.now - CONTEXT_WINDOW,
        history=namer.now - SESSION_HISTORY,
    )
    if own_only:
        rows = [r for r in rows if namer.own and r["user_hash"] == namer.own]
    namer.load([(r["user_hash"], r["work_board"], r["node"]) for r in rows])
    out = []
    for r in rows:
        item = None
        if r["key"] and not r["cleared"]:
            item = _item(r["key"], r["url"], r["title"], r["tracker"])
        step = {"step": r["step"], "sub_step": r["sub_step"] or None} if r["step"] else None
        out.append(
            {
                "session": r["session_id"],
                "team": r["team"] or None,
                "node": r["node"],
                "person": namer.person(r["user_hash"], r["work_board"], r["node"]),
                "item": item,
                "branch": r["branch"] or None,
                "step": step,
                "step_since": _time(r["step_at"]),
                "started_at": _time(r["started_at"]),
                "last_seen_at": _time(r["last_seen_at"]),
                # The coding harness of the session (TEMPA-136), so the board can split per harness.
                "harness": r.get("harness") or "unknown",
                "activity": {
                    "prompts": r["prompts"],
                    "tool_calls": r["tool_calls"],
                    "cost_usd": round(r["cost_usd"], 4),
                },
            }
        )
    return out


def step_durations(steps: Sequence[Sequence[str]], delivered_at: str) -> list[dict[str, Any]]:
    """Seconds per step from the ordered (ts, step, sub_step) changes up to delivery. Pure."""
    end = datetime.fromisoformat(delivered_at)
    totals: dict[str, float] = {}
    for i, (ts, step, _sub) in enumerate(steps):
        start = datetime.fromisoformat(ts)
        stop = datetime.fromisoformat(steps[i + 1][0]) if i + 1 < len(steps) else end
        totals[step] = totals.get(step, 0.0) + max(0.0, (stop - start).total_seconds())
    return [{"step": step, "seconds": round(seconds)} for step, seconds in totals.items()]


def delivered_rows(
    store: TelemetryStore,
    namer: Namer,
    scopes: Sequence[Path],
    start: datetime,
    end: datetime,
    *,
    own_only: bool,
    policy: str | None = None,
) -> list[dict[str, Any]]:
    tenant = namer.principal.tenant_id
    rows = store.work_delivered(tenant, scopes, start, end, window=start - ITEM_HISTORY)
    if own_only:
        rows = [r for r in rows if namer.own and any(p[0] == namer.own for p in r["people"])]
    rows = _with_policy(rows, store, namer, scopes, (start, end), policy)
    namer.load([(h, stamp, node) for r in rows for h, stamp, node in r["people"]])
    sessions = sorted({s for r in rows for s in r["session_ids"]})
    totals: dict[str, SessionTotalsRow] = {}
    if sessions:
        totals = {t["session_id"]: t for t in store.session_totals(tenant, sessions, start - ITEM_HISTORY)}
    out = []
    for r in rows:
        # One entry per pseudonym: named when any of their rows may name them.
        people: dict[str, dict[str, Any] | None] = {}
        for h, stamp, node in r["people"]:
            people[h] = people.get(h) or namer.person(h, stamp, node)
        named = sorted({p["name"] for p in people.values() if p}, key=str.lower)
        delivered_at = r["delivered_at"]
        first = datetime.fromisoformat(r["first_at"])
        mine = [totals[s] for s in r["session_ids"] if s in totals]
        out.append(
            {
                "item": _item(r["key"], r["url"], r["title"], r["tracker"]),
                "team": r["team"] or None,
                "people": named,
                "others": sum(1 for p in people.values() if p is None),
                "first_at": _time(r["first_at"]),
                "delivered_at": _time(delivered_at),
                "seconds_to_deliver": round((datetime.fromisoformat(delivered_at) - first).total_seconds()),
                "steps": step_durations(r["steps"], delivered_at),
                "sessions": len(r["session_ids"]),
                "cost_usd": round(sum(t["cost_usd"] for t in mine), 4),
                "tokens": int(sum(t["tokens"] for t in mine)),
                "harnesses": sorted({t.get("harness") or "unknown" for t in mine}),
            }
        )
    return out


BOARD_STEPS = tuple(s.id for s in DEFAULT_STEPS.steps)
"""The kanban's lanes in order (the web's STEP_ORDER); lanes of a custom step model follow in name order."""
MAX_PAGE = 1000
"""Cards at most per lane in one answer (`limit`, `column_limit`)."""


@dataclass(frozen=True)
class Page:
    """Which cards of the board to return (#675). `group` "column" pages each kanban lane on its own (an item
    without a step yet in the refine lane, as the board shows it); "all" pages every item as one list, keyed
    "all". `limit` is the cards per group (None: all), `limits` overrides it per group, `offsets` skips the
    first cards of a group."""

    group: str = "column"
    limit: int | None = None
    limits: Mapping[str, int] = field(default_factory=dict)
    offsets: Mapping[str, int] = field(default_factory=dict)

    @property
    def paged(self) -> bool:
        return self.group != "column" or self.limit is not None or bool(self.limits or self.offsets)


def _epoch(value: str | None) -> float:
    return datetime.fromisoformat(value).timestamp() if value else 0.0


def card_group(card: dict[str, Any], group: str) -> str:
    return "all" if group == "all" else card["column"] or "refine"


def _card_order(card: dict[str, Any], group: str) -> tuple[Any, ...]:
    """The board's order: in the deliver lane the most recently delivered first; elsewhere the items not
    started first (in refine), then the live ones, then the most recent activity. The list: live, then
    the most recent."""
    key = card["item"]["key"]
    if group == "deliver":
        return (-_epoch(card["delivered_at"]), key)
    if group == "all":
        return (not card["live"], -_epoch(card["last_at"]), key)
    return (card["column"] is not None, not card["live"], -_epoch(card["last_at"]), key)


def page_cards(cards: list[dict[str, Any]], page: Page) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The cards of each group in the board's order, cut to the page, and the total per group. Without
    paging every card in the order given. Pure."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for card in cards:
        groups.setdefault(card_group(card, page.group), []).append(card)
    order = [*BOARD_STEPS, *sorted(set(groups) - set(BOARD_STEPS))] if page.group == "column" else ["all"]
    totals = {g: len(groups[g]) for g in order if g in groups}
    if not page.paged:
        return cards, totals
    out: list[dict[str, Any]] = []
    for g in totals:
        start = page.offsets.get(g, 0)
        limit = page.limits.get(g, page.limit)
        ordered = sorted(groups[g], key=lambda c: _card_order(c, g))
        out.extend(ordered[start : None if limit is None else start + limit])
    return out, totals


def _with_cost(
    store: TelemetryStore,
    namer: Namer,
    cards: list[dict[str, Any]],
    sessions: Mapping[str, list[str]],
    start: datetime,
) -> None:
    """Each card's cost (of its whole sessions, as the delivered list counts it) and the harnesses they ran
    in, for the cards returned only."""
    wanted = sorted({s for c in cards for s in sessions[c["item"]["key"]]})
    totals: dict[str, SessionTotalsRow] = {}
    if wanted:
        rows = store.session_totals(namer.principal.tenant_id, wanted, start - ITEM_HISTORY)
        totals = {t["session_id"]: t for t in rows}
    for card in cards:
        mine = [totals[s] for s in sessions[card["item"]["key"]] if s in totals]
        card["cost_usd"] = round(sum(t["cost_usd"] for t in mine), 4)
        card["harnesses"] = sorted({t.get("harness") or "unknown" for t in mine})


def item_rows(
    store: TelemetryStore,
    namer: Namer,
    scopes: Sequence[Path],
    start: datetime,
    end: datetime,
    *,
    own_only: bool,
    policy: str | None = None,
) -> list[dict[str, Any]]:
    """Every card of the kanban view, unpaged (see `item_board`)."""
    return item_board(store, namer, scopes, start, end, own_only=own_only, policy=policy)[0]


def item_board(
    store: TelemetryStore,
    namer: Namer,
    scopes: Sequence[Path],
    start: datetime,
    end: datetime,
    *,
    own_only: bool,
    policy: str | None = None,
    page: Page | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Work items active in [start, end) and not delivered before it, each with its latest step, people,
    whether a session on it is live and its sessions' cost (TEMPA-047, the kanban view), cut to `page` (#675),
    and the total per lane (or "all"). Only the viewer's items if `own_only`, and only those with a session in
    which `policy` decided in the period when it is given (TEMPA-274)."""
    tenant = namer.principal.tenant_id
    rows = store.work_items(tenant, scopes, start, end, window=start - ITEM_HISTORY)
    if own_only:
        rows = [r for r in rows if namer.own and any(p[0] == namer.own for p in r["people"])]
    rows = _with_policy(rows, store, namer, scopes, (start, end), policy)
    namer.load([(h, stamp, node) for r in rows for h, stamp, node in r["people"]])
    live: set[str] = set()
    if rows:
        live = set(store.live_sessions(tenant, scopes, namer.now - ONLINE_WITHIN))
    out = []
    for r in rows:
        people: dict[str, dict[str, Any] | None] = {}
        for h, stamp, node in r["people"]:
            people[h] = people.get(h) or namer.person(h, stamp, node)
        delivered_at = _time(r["delivered_at"])
        step = (
            {"step": r["latest_step"], "sub_step": r["latest_sub_step"] or None} if r["latest_step"] else None
        )
        out.append(
            {
                "item": _item(r["key"], r["item_url"], r["item_title"], r["item_tracker"])
                | {"key": r["key"]},
                "team": r["item_team"] or None,
                "people": sorted({p["name"] for p in people.values() if p}, key=str.lower),
                "others": sum(1 for p in people.values() if p is None),
                "you": any(p and p.get("you") for p in people.values()),
                "column": "deliver" if delivered_at else (r["latest_step"] or None),
                "step": step,
                "step_since": _time(r["step_at"]),
                "first_at": _time(r["first_at"]),
                "last_at": _time(r["last_at"]),
                "delivered_at": delivered_at,
                "live": any(s in live for s in r["session_ids"]),
                "sessions": len(r["session_ids"]),
            }
        )
    cards, totals = page_cards(out, page or Page())
    _with_cost(store, namer, cards, {r["key"]: r["session_ids"] for r in rows}, start)
    return cards, totals


# --- the work item log (TEMPA-049) -------------------------------------------------------------------------

ITEM_LOG_LIMIT = 5000
"""Events at most in one work item log; the API says when it cut the list."""
REPO_KEY = re.compile(r"^[^#/: ]+/[^#: ]+#[0-9]+$")


def normalise_key(key: str) -> str:
    """GitHub and GitLab keys (org/repo#45) in lower case, as the `work_events` view stores them."""
    return key.lower() if REPO_KEY.match(key) else key


def item_stretches(changes: Sequence[tuple[str, str, bool]], key: str) -> list[tuple[str | None, str | None]]:
    """When one session worked on `key`, from its ordered (at, item key, cleared) work.item events: a list of
    [start, end) with None for open ends. Events before the session's first item count for that item. Pure."""
    out: list[tuple[str | None, str | None]] = []
    start: str | None = None
    inside = False
    for i, (at, item, cleared) in enumerate(changes):
        mine = normalise_key(item) == key and not cleared
        if mine and not inside:
            start, inside = (None if i == 0 else at), True
        elif not mine and inside:
            out.append((start, at))
            inside = False
    if inside:
        out.append((start, None))
    return out


def _within(at: str, stretches: Sequence[tuple[str | None, str | None]]) -> bool:
    return any((s is None or at >= s) and (e is None or at < e) for s, e in stretches)


def _policies(raw: str) -> list[str]:
    raw = (raw or "").strip()
    if raw.startswith("["):
        try:
            return [str(p) for p in json.loads(raw) if p]
        except ValueError:
            return []
    return [p for p in raw.split(",") if p]


def timeline_entry(row: Mapping[str, Any]) -> dict[str, Any]:
    """One event of the log: its kind, the fields that kind shows, and whether it is notable. Pure."""
    event = row["event"]
    entry: dict[str, Any] = {"at": _time(row["at"]), "session": row["session_id"], "event": event}
    if event == "policy.decision":
        decision = row["verdict"] or "allow"
        entry |= {
            "kind": "decision",
            "origin": "tempa",
            "tool": row["tool"] or None,
            "decision": decision,
            "policies": _policies(row["policies"]),
            "notable": decision not in ("allow", "defer"),
        }
    elif event == "claude_code.tool_decision":
        decision = row["verdict"] or None
        entry |= {
            "kind": "decision",
            "origin": "claude-code",
            "tool": row["tool"] or None,
            "decision": decision,
            "source": row["origin_source"] or None,
            "notable": decision == "reject",
        }
    elif event == "claude_code.tool_result":
        ok = str(row["success"]).lower() != "false"
        entry |= {
            "kind": "tool",
            "tool": row["tool"] or None,
            "success": ok,
            "duration_ms": _number(row["duration_ms"]),
            "notable": not ok,
        }
    elif event == "claude_code.user_prompt":
        entry |= {"kind": "prompt", "notable": False}
    elif event == "claude_code.api_request":
        entry |= {
            "kind": "model",
            "model": row["model"] or None,
            "cost_usd": _number(row["cost_usd"]),
            "notable": False,
        }
    elif event == "claude_code.api_error":
        entry |= {
            "kind": "error",
            "model": row["model"] or None,
            "status_code": row["status_code"] or None,
            "notable": True,
        }
    elif event == "work.step":
        entry |= {
            "kind": "step",
            "step": row["step_id"] or None,
            "sub_step": row["sub_step_id"] or None,
            "notable": True,
        }
    elif event == "work.item":
        entry |= {"kind": "item", "key": normalise_key(row["item_key"]) or None, "notable": True}
    elif event.startswith("session."):
        entry |= {"kind": "session", "what": event.removeprefix("session."), "notable": True}
    else:
        entry |= {"kind": "other", "notable": False}
    return entry


def _number(value: Any) -> float | None:
    try:
        return round(float(value), 6) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def item_log(
    store: TelemetryStore, namer: Namer, scopes: Sequence[Path], key: str, *, own_only: bool
) -> dict[str, Any] | None:
    """Everything that happened on one work item, oldest first, with a summary; None when out of scope."""
    key = normalise_key(key)
    tenant = namer.principal.tenant_id
    changes = store.item_changes(tenant, scopes, key, namer.now - ITEM_LOG_HISTORY)
    per_session: dict[str, list[tuple[str, str, bool]]] = {}
    for c in changes:
        per_session.setdefault(c["session_id"], []).append((c["at"], c["item_key"], c["cleared"]))
    stretches = {s: item_stretches(ch, key) for s, ch in per_session.items()}
    stretches = {s: st for s, st in stretches.items() if st}
    if not stretches:
        return None
    # Look back a day before the first switch to the item, for the events before a session's first item.
    first = min(datetime.fromisoformat(ch[0][0]) for ch in per_session.values())
    since = first.replace(tzinfo=UTC) - timedelta(days=1)
    rows = [
        r
        for r in store.item_events(tenant, scopes, sorted(stretches), since)
        if _within(r["at"], stretches[r["session_id"]])
    ]
    if own_only and not any(namer.own and r["user_hash"] == namer.own for r in rows):
        return None
    truncated = len(rows) > ITEM_LOG_LIMIT
    rows = rows[:ITEM_LOG_LIMIT]
    namer.load([(r["user_hash"], r["work_board"], r["node"]) for r in rows])
    people: dict[str, dict[str, Any] | None] = {}
    events = []
    for r in rows:
        person = namer.person(r["user_hash"], r["work_board"], r["node"])
        people[r["user_hash"]] = people.get(r["user_hash"]) or person
        events.append(timeline_entry(r) | {"person": person, "team": r["team"] or None})
    items = [r for r in rows if r["event"] == "work.item" and normalise_key(r["item_key"]) == key]
    latest = items[-1] if items else None
    steps = [
        (r["at"], r["step_id"], r["sub_step_id"]) for r in rows if r["event"] == "work.step" and r["step_id"]
    ]
    delivered = next((at for at, step, _ in steps if step == "deliver"), None)
    last = rows[-1]["at"] if rows else None
    end: str | None = delivered or last
    sessions = []
    for session in sorted(stretches):
        mine = [e for e in events if e["session"] == session]
        if not mine:
            continue
        sessions.append(
            {
                "session": session,
                "person": mine[0]["person"],
                "team": mine[0]["team"],
                "first_at": mine[0]["at"],
                "last_at": mine[-1]["at"],
                "events": len(mine),
                "cost_usd": round(sum(e.get("cost_usd") or 0 for e in mine), 4),
            }
        )
    return {
        "item": {
            "key": key,
            "url": (latest["item_url"] or None) if latest else None,
            "title": (latest["item_title"] or None) if latest else None,
            "tracker": (latest["item_tracker"] or None) if latest else None,
        },
        "team": next((r["team"] for r in rows if r["team"]), None),
        "people": sorted({p["name"] for p in people.values() if p}, key=str.lower),
        "others": sum(1 for p in people.values() if p is None),
        "first_at": _time(rows[0]["at"]) if rows else None,
        "last_at": _time(last) if last else None,
        "delivered_at": _time(delivered) if delivered else None,
        "step": {"step": steps[-1][1], "sub_step": steps[-1][2] or None} if steps else None,
        "steps": step_durations(steps, end) if steps and end else [],
        "sessions": sessions,
        "cost_usd": round(sum(s["cost_usd"] for s in sessions), 4),
        "truncated": truncated,
        "events": events,
    }
