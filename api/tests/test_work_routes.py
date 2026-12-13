"""The work board API (TEMPA-036): scoping, own-only for developers, and names only where allowed."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import User
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.services.work_board import (
    Page,
    item_stretches,
    normalise_key,
    page_cards,
    step_durations,
    timeline_entry,
)
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tests import telemetry_samples as s
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config

LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
DEV = entra_token("dev@example.com", ["grp-platform"])
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
SALT = tenant_salt(s.PSEUDONYM_SECRET, "devleaps")
NAMED = "{ mode: open, value: { visibility: named, approved_ref: 'https://docs.example.org/doc/dpia' } }"


class FakeClickHouse:
    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {
            "now": [],
            "delivered": [],
            "session_totals": [],
            "items": [],
            "live_sessions": [],
            "policy_sessions": [],
            "item_sessions": [],
            "item_events": [],
        }
        self.calls: list[tuple[str, dict[str, str]]] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        name = sql.split("\n", 1)[0].removeprefix("-- query: ").strip()
        self.calls.append((name, params))
        return self.rows[name]


@pytest.fixture
def ch(app: FastAPI, settings: Settings) -> FakeClickHouse:
    settings.telemetry_pseudonym_secret = SecretStr(s.PSEUDONYM_SECRET)
    fake = FakeClickHouse()
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: fake)
    return fake


def config(tmp_path: Path, named: bool, sha: str) -> Path:
    repo = tmp_path / sha
    shutil.copytree(CONFIG_FIXTURE, repo)
    if named:
        node = repo / "nodes" / "opco-nl" / "dept-delivery" / "team-platform" / "node.yaml"
        node.write_text(node.read_text().replace("settings:\n", f"settings:\n  work_board: {NAMED}\n", 1))
    return repo


def user_hash(db: Session, email: str) -> str:
    user = db.scalar(select(User).where(User.email == email))
    assert user is not None
    return pseudonymise(SALT, str(user.id))


def now_row(user: str, stamp: str, **extra: Any) -> dict[str, Any]:
    row = {
        "session_id": f"sess-{user[:6]}",
        "team": "team-platform",
        "node": "team-platform",
        "node_path": "devleaps.opco-nl.dept-delivery.team-platform",
        "user_hash": user,
        "started_at": "2026-10-18 09:00:00",
        "last_seen_at": "2026-10-18 10:00:00",
        "prompts": "12",
        "tool_calls": "40",
        "cost_usd": 1.2345678,
        "key": "Devleaps/shop#174",
        "url": "https://github.com/Devleaps/shop/issues/174",
        "title": "Recruitment board",
        "tracker": "github",
        "branch": "174-recruitment",
        "cleared": 0,
        "item_at": "2026-10-18 09:05:00",
        "step": "develop",
        "sub_step": "test",
        "step_at": "2026-10-18 09:50:00",
        "work_board": stamp,
    }
    return row | extra


def sign_in(client: TestClient, *tokens: str) -> None:
    for token in tokens:
        assert client.get("/v1/me", headers=auth(token)).status_code == 200


def test_named_rows_get_names_team_rows_do_not(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=True, sha="named"), sha="named")
    sign_in(client, LEAD, DEV, OWNER)
    dev, owner = user_hash(db, "dev@example.com"), user_hash(db, "owner@example.com")
    ch.rows["now"] = [
        now_row(dev, "named", harness="copilot"),
        now_row(owner, "team", session_id="sess-team", harness=""),
    ]

    body = client.get("/v1/work/now", params={"node": "team-platform"}, headers=auth(LEAD)).json()
    # The session's harness (TEMPA-136); a session no harness can be told for is unknown.
    assert [r["harness"] for r in body["rows"]] == ["copilot", "unknown"]
    assert body["own_only"] is False
    assert [r["person"] for r in body["rows"]] == [{"name": "Dev", "you": False}, None]
    first = body["rows"][0]
    assert first["item"] == {
        "key": "Devleaps/shop#174",
        "url": "https://github.com/Devleaps/shop/issues/174",
        "title": "Recruitment board",
        "tracker": "github",
    }
    assert first["step"] == {"step": "develop", "sub_step": "test"}
    assert first["activity"] == {"prompts": 12, "tool_calls": 40, "cost_usd": 1.2346}
    assert first["step_since"] == "2026-10-18T09:50:00+00:00"
    assert dev not in json.dumps(body) and owner not in json.dumps(body)
    assert ch.calls[0][1]["paths"] == "['devleaps.opco-nl.dept-delivery.team-platform']"


def test_switching_back_to_team_hides_names_at_once(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=True, sha="named"), sha="named")
    sign_in(client, LEAD, DEV)
    ch.rows["now"] = [now_row(user_hash(db, "dev@example.com"), "named")]
    publish_config(db, config(tmp_path, named=False, sha="team"), sha="team")
    body = client.get("/v1/work/now", headers=auth(LEAD)).json()
    assert body["rows"][0]["person"] is None


def test_a_developer_sees_only_their_own_work_by_name(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=False, sha="team"), sha="team")
    sign_in(client, DEV, OWNER)
    dev, owner = user_hash(db, "dev@example.com"), user_hash(db, "owner@example.com")
    ch.rows["now"] = [now_row(dev, "team"), now_row(owner, "team", session_id="sess-other")]
    body = client.get("/v1/work/now", headers=auth(DEV)).json()
    assert body["own_only"] is True
    assert [(r["session"], r["person"]) for r in body["rows"]] == [
        (f"sess-{dev[:6]}", {"name": "Dev", "you": True})
    ]


def test_without_tool_details_a_card_shows_the_key_and_counts_but_no_title_link_or_branch(
    client: TestClient, ch: FakeClickHouse, db: Session
) -> None:
    """#648: ingest drops a work item's title, URL and branch unless the repo's profile turns on tool details,
    so ClickHouse gives empty strings; the board still shows the item by its key, its step and its counts."""
    publish_config(db)
    sign_in(client, LEAD, DEV)
    ch.rows["now"] = [now_row(user_hash(db, "dev@example.com"), "team", title="", url="", branch="")]
    [row] = client.get("/v1/work/now", headers=auth(LEAD)).json()["rows"]
    assert row["item"] == {"key": "Devleaps/shop#174", "url": None, "title": None, "tracker": "github"}
    assert row["branch"] is None
    assert row["step"] == {"step": "develop", "sub_step": "test"}
    assert row["activity"] == {"prompts": 12, "tool_calls": 40, "cost_usd": 1.2346}


def test_scope_and_errors(client: TestClient, ch: FakeClickHouse, db: Session, app: FastAPI) -> None:
    publish_config(db)
    assert client.get("/v1/work/now", params={"node": "opco-sr"}, headers=auth(LEAD)).status_code == 403
    assert client.get("/v1/work/now", params={"node": "nope"}, headers=auth(LEAD)).status_code == 404
    bad = client.get(
        "/v1/work/delivered",
        params={"from": "2026-10-18T00:00:00Z", "to": "2026-10-17T00:00:00Z"},
        headers=auth(LEAD),
    )
    assert bad.status_code == 422
    app.dependency_overrides[get_telemetry_store] = lambda: None
    assert client.get("/v1/work/now", headers=auth(LEAD)).status_code == 503


def test_delivered(client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path) -> None:
    publish_config(db, config(tmp_path, named=True, sha="named"), sha="named")
    sign_in(client, LEAD, DEV)
    dev = user_hash(db, "dev@example.com")
    ch.rows["delivered"] = [
        {
            "key": "Devleaps/shop#174",
            "url": "https://github.com/Devleaps/shop/issues/174",
            "title": "",
            "tracker": "github",
            "team": "team-platform",
            "first_at": "2026-10-17 09:00:00",
            "delivered_at": "2026-10-17 15:00:00",
            "session_ids": ["s1", "s2"],
            "people": [
                [dev, "named", "team-platform"],
                [dev, "team", "team-platform"],
                ["f" * 32, "team", "team-platform"],
            ],
            "steps": [
                ["2026-10-17 09:00:00", "refine", "plan"],
                ["2026-10-17 10:00:00", "develop", "build"],
                ["2026-10-17 13:00:00", "develop", "test"],
                ["2026-10-17 14:00:00", "review", "pr-open"],
                ["2026-10-17 15:00:00", "deliver", "merged"],
            ],
        }
    ]
    ch.rows["session_totals"] = [
        {"session_id": "s1", "cost_usd": 1.5, "tokens": "1000", "harness": "claude-code"},
        {"session_id": "s2", "cost_usd": 0.25, "tokens": "500", "harness": "copilot"},
    ]
    body = client.get("/v1/work/delivered", headers=auth(LEAD)).json()
    (row,) = body["rows"]
    assert row["item"]["title"] is None
    assert row["people"] == ["Dev"] and row["others"] == 1
    assert row["seconds_to_deliver"] == 6 * 3600
    assert row["steps"] == [
        {"step": "refine", "seconds": 3600},
        {"step": "develop", "seconds": 4 * 3600},
        {"step": "review", "seconds": 3600},
        {"step": "deliver", "seconds": 0},
    ]
    assert (row["sessions"], row["cost_usd"], row["tokens"]) == (2, 1.75, 1500)
    assert row["harnesses"] == ["claude-code", "copilot"]
    assert dev not in json.dumps(body)


def test_step_durations_without_steps() -> None:
    assert step_durations([], "2026-10-17 15:00:00") == []


def item_row(people: list[tuple[str, str]], **extra: Any) -> dict[str, Any]:
    row = {
        "key": "Devleaps/shop#174",
        "item_url": "https://github.com/Devleaps/shop/issues/174",
        "item_title": "Recruitment board",
        "item_tracker": "github",
        "item_team": "team-platform",
        "first_at": "2026-10-17 09:00:00",
        "last_at": "2026-10-18 10:00:00",
        "latest_step": "develop",
        "latest_sub_step": "test",
        "step_at": "2026-10-18 09:50:00",
        "delivered_at": "1970-01-01 00:00:00",
        "session_ids": ["sess-a", "sess-b"],
        "people": [(h, stamp, "team-platform") for h, stamp in people],
    }
    return row | extra


def test_items_one_card_per_issue_with_column_people_and_live(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=True, sha="named"), sha="named")
    sign_in(client, LEAD, DEV, OWNER)
    dev, owner = user_hash(db, "dev@example.com"), user_hash(db, "owner@example.com")
    ch.rows["items"] = [
        item_row([(dev, "named"), (owner, "team")]),
        item_row(
            [(owner, "team")],
            key="Devleaps/shop#9",
            item_title="",
            item_url="",
            latest_step="deliver",
            latest_sub_step="merged",
            delivered_at="2026-10-18 08:00:00",
            session_ids=["sess-c"],
        ),
        item_row(
            [(owner, "team")],
            key="SHOP-3",
            latest_step="",
            latest_sub_step="",
            step_at="1970-01-01 00:00:00",
        ),
    ]
    ch.rows["live_sessions"] = [{"session_id": "sess-b"}]

    response = client.get(
        "/v1/work/items",
        params={"node": "team-platform", "from": "2026-10-11T00:00:00Z", "to": "2026-10-18T12:00:00Z"},
        headers=auth(LEAD),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    first, delivered, unstarted = body["rows"]
    assert (first["column"], first["step"], first["live"], first["sessions"]) == (
        "develop",
        {"step": "develop", "sub_step": "test"},
        True,
        2,
    )
    assert (first["people"], first["others"], first["you"]) == (["Dev"], 1, False)
    assert first["step_since"] == "2026-10-18T09:50:00+00:00"
    assert delivered["column"] == "deliver" and delivered["live"] is False
    assert delivered["delivered_at"] == "2026-10-18T08:00:00+00:00"
    assert delivered["item"] == {"key": "Devleaps/shop#9", "url": None, "title": None, "tracker": "github"}
    assert (unstarted["column"], unstarted["step"], unstarted["step_since"]) == (None, None, None)
    assert dev not in json.dumps(body) and owner not in json.dumps(body)
    name, params = ch.calls[0]
    assert (
        name == "items"
        and params["from"] == "2026-10-11 00:00:00"
        and params["window"] == "2026-09-11 00:00:00"
    )
    assert ch.calls[1][0] == "live_sessions"


def test_items_for_a_developer_are_their_own_and_errors(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=False, sha="team"), sha="team")
    sign_in(client, DEV, OWNER)
    dev, owner = user_hash(db, "dev@example.com"), user_hash(db, "owner@example.com")
    ch.rows["items"] = [item_row([(dev, "team")]), item_row([(owner, "team")], key="Devleaps/shop#2")]
    body = client.get("/v1/work/items", headers=auth(DEV)).json()
    assert body["own_only"] is True
    assert [(r["item"]["key"], r["you"], r["people"]) for r in body["rows"]] == [
        ("Devleaps/shop#174", True, ["Dev"])
    ]
    bad = client.get(
        "/v1/work/items",
        params={"from": "2026-10-18T00:00:00Z", "to": "2026-10-17T00:00:00Z"},
        headers=auth(DEV),
    )
    assert bad.status_code == 422
    ch.rows["items"] = []
    client.get("/v1/work/items", headers=auth(DEV))
    assert ch.calls[-1][0] == "items"  # no live-session lookup without items


def test_items_filtered_by_policy_keep_the_items_where_it_decided(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    """The dashboard's drill-down (TEMPA-274): a decision count opens the work where that policy decided."""
    publish_config(db, config(tmp_path, named=False, sha="team"), sha="team")
    sign_in(client, LEAD, DEV)
    dev = user_hash(db, "dev@example.com")
    ch.rows["items"] = [
        item_row([(dev, "team")], session_ids=["sess-a"]),
        item_row([(dev, "team")], key="Devleaps/shop#2", session_ids=["sess-b", "sess-c"]),
        item_row([(dev, "team")], key="Devleaps/shop#3", session_ids=["sess-d"]),
    ]
    ch.rows["policy_sessions"] = [{"session_id": "sess-c"}, {"session_id": "sess-d"}]
    period = {"from": "2026-10-11T00:00:00Z", "to": "2026-10-18T00:00:00Z"}

    body = client.get(
        "/v1/work/items",
        params={"node": "team-platform", "policy": "python_uv"} | period,
        headers=auth(LEAD),
    ).json()
    assert [r["item"]["key"] for r in body["rows"]] == ["Devleaps/shop#2", "Devleaps/shop#3"]
    assert body["policy"] == "python_uv"
    name, params = next(c for c in ch.calls if c[0] == "policy_sessions")
    assert params == {
        "tenant": "devleaps",
        "paths": "['devleaps.opco-nl.dept-delivery.team-platform']",
        "from": "2026-10-11 00:00:00",
        "to": "2026-10-18 00:00:00",
        "policy": "python_uv",
    }

    ch.calls.clear()
    body = client.get("/v1/work/items", params={"node": "team-platform"} | period, headers=auth(LEAD)).json()
    assert len(body["rows"]) == 3 and body["policy"] is None
    assert "policy_sessions" not in [c[0] for c in ch.calls]


def test_delivered_filtered_by_policy_and_its_refusals(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=False, sha="team"), sha="team")
    sign_in(client, LEAD, DEV)
    row = {
        "key": "Devleaps/shop#174",
        "url": "",
        "title": "",
        "tracker": "github",
        "team": "team-platform",
        "first_at": "2026-10-17 09:00:00",
        "delivered_at": "2026-10-17 15:00:00",
        "session_ids": ["s1"],
        "people": [],
        "steps": [],
    }
    ch.rows["delivered"] = [row, row | {"key": "Devleaps/shop#9", "session_ids": ["s2"]}]
    ch.rows["policy_sessions"] = [{"session_id": "s2"}]
    body = client.get("/v1/work/delivered", params={"policy": "(none)"}, headers=auth(LEAD)).json()
    assert [r["item"]["key"] for r in body["rows"]] == ["Devleaps/shop#9"]
    assert body["policy"] == "(none)"
    # The policy narrows, never widens: outside the viewer's scope stays 403, and an empty id is refused.
    assert (
        client.get(
            "/v1/work/delivered", params={"node": "opco-sr", "policy": "x"}, headers=auth(LEAD)
        ).status_code
        == 403
    )
    assert client.get("/v1/work/delivered", params={"policy": ""}, headers=auth(LEAD)).status_code == 422
    assert client.get("/v1/work/items", params={"policy": "x" * 201}, headers=auth(LEAD)).status_code == 422


# --- paging the kanban lanes and the list (#675) -----------------------------------------------------------


def board_rows(dev: str) -> list[dict[str, Any]]:
    """25 items in develop (#100 the most recent, #124 the oldest; #110 live), 3 in review, 1 not started and
    2 delivered."""
    develop = [
        item_row(
            [(dev, "team")],
            key=f"org/repo#{100 + i}",
            last_at=f"2026-10-18 {9 - i // 6:02d}:{59 - i:02d}:00",
            session_ids=[f"sess-{100 + i}"],
        )
        for i in range(25)
    ]
    review = [
        item_row([(dev, "team")], key=f"org/repo#{200 + i}", latest_step="review", session_ids=[f"r{i}"])
        for i in range(3)
    ]
    unstarted = item_row([(dev, "team")], key="ABC-1", latest_step="", latest_sub_step="", session_ids=["u"])
    delivered = [
        item_row(
            [(dev, "team")],
            key=f"org/repo#{300 + i}",
            latest_step="deliver",
            delivered_at=f"2026-10-1{5 + i} 08:00:00",
            session_ids=[f"d{i}"],
        )
        for i in range(2)
    ]
    return [*develop, *review, unstarted, *delivered]


def keys(body: dict[str, Any], column: str | None = None) -> list[str]:
    return [r["item"]["key"] for r in body["rows"] if column is None or (r["column"] or "refine") == column]


def items(client: TestClient, **params: Any) -> Any:
    response = client.get("/v1/work/items", params=params, headers=auth(LEAD))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def board(client: TestClient, ch: FakeClickHouse, db: Session) -> FakeClickHouse:
    publish_config(db)
    sign_in(client, LEAD, DEV)
    ch.rows["items"] = board_rows(user_hash(db, "dev@example.com"))
    ch.rows["live_sessions"] = [{"session_id": "sess-110"}]
    return ch


def test_items_return_at_most_limit_cards_per_column_with_the_totals(
    client: TestClient, board: FakeClickHouse
) -> None:
    body = items(client, limit=20)
    assert body["totals"] == {"refine": 1, "develop": 25, "review": 3, "deliver": 2}
    assert (body["limit"], body["group"]) == (20, "column")
    # Each lane in board order, in the board's sort: live first, then the most recent; deliver by delivery.
    develop = keys(body, "develop")
    assert len(develop) == 20
    assert develop[:3] == ["org/repo#110", "org/repo#100", "org/repo#101"]
    assert "org/repo#124" not in develop
    assert keys(body, "review") == ["org/repo#200", "org/repo#201", "org/repo#202"]
    assert keys(body, "deliver") == ["org/repo#301", "org/repo#300"]
    assert keys(body)[0] == "ABC-1"


def test_an_offset_pages_one_column_and_leaves_the_others_at_their_start(
    client: TestClient, board: FakeClickHouse
) -> None:
    first = keys(items(client, limit=20), "develop")
    body = items(client, limit=20, offset="develop:20")
    rest = keys(body, "develop")
    assert len(rest) == 5 and not set(rest) & set(first)
    assert len(keys(body, "review")) == 3
    assert body["totals"]["develop"] == 25


def test_a_column_limit_opens_one_lane_further_in_one_call(client: TestClient, board: FakeClickHouse) -> None:
    body = items(client, limit=2, column_limit=["develop:40", "deliver:1"])
    assert len(keys(body, "develop")) == 25
    assert len(keys(body, "review")) == 2
    assert keys(body, "deliver") == ["org/repo#301"]


def test_the_list_pages_every_item_as_one_group(client: TestClient, board: FakeClickHouse) -> None:
    body = items(client, group="all", limit=20)
    assert body["totals"] == {"all": 31}
    assert len(body["rows"]) == 20
    assert keys(body)[0] == "org/repo#110"  # live first, then the most recent activity
    more = items(client, group="all", limit=20, offset="all:20")
    assert len(more["rows"]) == 11 and not set(keys(more)) & set(keys(body))


def test_without_paging_every_item_comes_in_the_old_order_with_totals(
    client: TestClient, board: FakeClickHouse
) -> None:
    body = items(client)
    assert len(body["rows"]) == 31 and body["limit"] is None
    assert keys(body)[:2] == ["org/repo#100", "org/repo#101"]
    assert body["totals"]["develop"] == 25


def test_cards_carry_the_cost_of_their_sessions_for_the_shown_cards_only(
    client: TestClient, board: FakeClickHouse
) -> None:
    board.rows["session_totals"] = [
        {"session_id": "sess-110", "cost_usd": 1.25, "tokens": "100", "harness": "claude-code"},
        {"session_id": "r0", "cost_usd": 0.5, "tokens": "50", "harness": "codex"},
    ]
    body = items(client, limit=1)
    by_key = {r["item"]["key"]: r for r in body["rows"]}
    assert (by_key["org/repo#110"]["cost_usd"], by_key["org/repo#110"]["harnesses"]) == (
        1.25,
        ["claude-code"],
    )
    assert (by_key["org/repo#200"]["cost_usd"], by_key["org/repo#200"]["harnesses"]) == (0.5, ["codex"])
    assert (by_key["ABC-1"]["cost_usd"], by_key["ABC-1"]["harnesses"]) == (0, [])
    _, params = next(c for c in board.calls if c[0] == "session_totals")
    assert params["sessions"] == "['d1','r0','sess-110','u']"


def test_lanes_of_a_custom_step_model_follow_the_standard_ones() -> None:
    def card(key: str, column: str | None) -> dict[str, Any]:
        return {"item": {"key": key}, "column": column, "live": False, "last_at": None, "delivered_at": None}

    cards = [card("a", "qa"), card("b", "develop"), card("c", None), card("d", "deliver"), card("e", "audit")]
    rows, totals = page_cards(cards, Page(limit=5))
    assert list(totals) == ["refine", "develop", "deliver", "audit", "qa"]
    assert [r["item"]["key"] for r in rows] == ["c", "b", "d", "e", "a"]
    assert page_cards(cards, Page()) == (cards, totals)


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 1001},
        {"offset": "develop"},
        {"offset": "develop:-1"},
        {"offset": "develop:x"},
        {"column_limit": "develop:0"},
        {"column_limit": ":20"},
        {"group": "team"},
    ],
)
def test_bad_paging_is_refused(client: TestClient, board: FakeClickHouse, params: dict[str, Any]) -> None:
    assert client.get("/v1/work/items", params=params, headers=auth(LEAD)).status_code == 422


# --- the work item log (TEMPA-049) -------------------------------------------------------------------------

KEY = "devleaps/shop#174"


def test_keys_of_repo_issues_are_lower_case_others_are_kept() -> None:
    assert normalise_key("Devleaps/Shop#174") == KEY
    assert normalise_key("group/sub/App#9") == "group/sub/app#9"
    for key in ("TEMPA-037", "AB#12", "https://docs.example.org/doc/x"):
        assert normalise_key(key) == key


def test_item_stretches_cut_a_session_into_its_work_on_one_item() -> None:
    changes = [
        ("2026-10-18 09:00:00", "devleaps/shop#174", False),  # the branch, at session start
        ("2026-10-18 09:00:05", "Devleaps/shop#174", False),  # the prompt, other case: the same item
        ("2026-10-18 10:00:00", "SHOP-9", False),
        ("2026-10-18 11:00:00", "Devleaps/shop#174", False),
        ("2026-10-18 12:00:00", "", True),
    ]
    assert item_stretches(changes, KEY) == [
        (None, "2026-10-18 10:00:00"),
        ("2026-10-18 11:00:00", "2026-10-18 12:00:00"),
    ]
    assert item_stretches([("2026-10-18 09:00:00", "SHOP-9", False)], KEY) == []
    assert item_stretches(
        [("2026-10-18 09:00:00", "SHOP-9", False), ("2026-10-18 09:10:00", KEY, False)], KEY
    ) == [("2026-10-18 09:10:00", None)]


def event_row(at: str, event: str, user: str = "", **extra: Any) -> dict[str, Any]:
    row = {
        "at": at,
        "session_id": "sess-a",
        "event": event,
        "user_hash": user,
        "work_board": "named",
        "node": "team-platform",
        "team": "team-platform",
        "profile_version": "v1",
        "tool": "",
        "verdict": "",
        "origin_source": "",
        "policies": "",
        "step_id": "",
        "sub_step_id": "",
        "item_key": "",
        "item_url": "",
        "item_title": "",
        "item_tracker": "",
        "success": "",
        "duration_ms": "",
        "model": "",
        "cost_usd": "",
        "status_code": "",
    }
    return row | extra


def test_timeline_entries_show_kinds_and_mark_the_notable_ones() -> None:
    deny = timeline_entry(
        event_row(
            "2026-10-18 09:01:00", "policy.decision", tool="Bash", verdict="deny", policies='["python_uv"]'
        )
    )
    assert (deny["kind"], deny["decision"], deny["policies"], deny["notable"]) == (
        "decision",
        "deny",
        ["python_uv"],
        True,
    )
    for verdict in ("allow", "defer"):
        assert (
            timeline_entry(event_row("2026-10-18 09:01:00", "policy.decision", verdict=verdict))["notable"]
            is False
        )
    failed = timeline_entry(
        event_row("2026-10-18 09:02:00", "claude_code.tool_result", tool="Bash", success="false")
    )
    assert (failed["kind"], failed["success"], failed["notable"]) == ("tool", False, True)
    model = timeline_entry(
        event_row("2026-10-18 09:03:00", "claude_code.api_request", model="opus", cost_usd="0.42")
    )
    assert (model["kind"], model["cost_usd"], model["notable"]) == ("model", 0.42, False)
    step = timeline_entry(
        event_row("2026-10-18 09:04:00", "work.step", step_id="develop", sub_step_id="test")
    )
    assert (step["kind"], step["step"], step["sub_step"], step["notable"]) == (
        "step",
        "develop",
        "test",
        True,
    )
    offline = timeline_entry(event_row("2026-10-18 09:05:00", "session.offline_cached"))
    assert (offline["kind"], offline["what"]) == ("session", "offline_cached")
    prompt = timeline_entry(event_row("2026-10-18 09:06:00", "claude_code.user_prompt"))
    assert prompt["kind"] == "prompt" and "prompt" not in {k for k in prompt if k != "kind"}


def test_item_log_summary_people_and_events(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=True, sha="named"), sha="named")
    sign_in(client, LEAD, DEV)
    dev = user_hash(db, "dev@example.com")
    ch.rows["item_sessions"] = [
        {
            "session_id": "sess-a",
            "at": "2026-10-18 09:00:00",
            "item_key": "devleaps/shop#174",
            "cleared": 0,
        },
        {
            "session_id": "sess-a",
            "at": "2026-10-18 09:00:05",
            "item_key": "Devleaps/shop#174",
            "cleared": 0,
        },
        {"session_id": "sess-a", "at": "2026-10-18 09:30:00", "item_key": "SHOP-9", "cleared": 0},
    ]
    ch.rows["item_events"] = [
        event_row("2026-10-18 08:59:59", "claude_code.user_prompt", dev),
        event_row(
            "2026-10-18 09:00:05",
            "work.item",
            dev,
            item_key="Devleaps/shop#174",
            item_url="https://github.com/Devleaps/shop/issues/174",
            item_title="Recruitment board",
            item_tracker="github",
        ),
        event_row("2026-10-18 09:01:00", "work.step", dev, step_id="develop", sub_step_id="build"),
        event_row(
            "2026-10-18 09:02:00", "policy.decision", dev, tool="Bash", verdict="deny", policies="python_uv"
        ),
        event_row("2026-10-18 09:03:00", "claude_code.api_request", dev, model="opus", cost_usd="0.5"),
        event_row("2026-10-18 09:10:00", "work.step", dev, step_id="deliver", sub_step_id="merged"),
        event_row("2026-10-18 09:31:00", "policy.decision", dev, tool="Edit", verdict="allow"),  # SHOP-9's
    ]
    response = client.get("/v1/work/item", params={"key": "Devleaps/shop#174"}, headers=auth(LEAD))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["item"] == {
        "key": KEY,
        "url": "https://github.com/Devleaps/shop/issues/174",
        "title": "Recruitment board",
        "tracker": "github",
    }
    assert (body["people"], body["others"], body["team"]) == (["Dev"], 0, "team-platform")
    assert body["delivered_at"] == "2026-10-18T09:10:00+00:00"
    assert body["steps"] == [{"step": "develop", "seconds": 540}, {"step": "deliver", "seconds": 0}]
    assert body["cost_usd"] == 0.5 and body["truncated"] is False
    assert [e["kind"] for e in body["events"]] == ["prompt", "item", "step", "decision", "model", "step"]
    assert body["events"][0]["person"] == {"name": "Dev", "you": False}
    assert body["sessions"] == [
        {
            "session": "sess-a",
            "person": {"name": "Dev", "you": False},
            "team": "team-platform",
            "first_at": "2026-10-18T08:59:59+00:00",
            "last_at": "2026-10-18T09:10:00+00:00",
            "events": 6,
            "cost_usd": 0.5,
        }
    ]
    assert dev not in json.dumps(body)
    assert ch.calls[0][0] == "item_sessions" and ch.calls[0][1]["key"] == KEY
    assert ch.calls[1][1]["sessions"] == "['sess-a']"


def test_item_log_unknown_or_someone_elses_is_404(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path
) -> None:
    publish_config(db, config(tmp_path, named=False, sha="team"), sha="team")
    sign_in(client, DEV, OWNER)
    assert client.get("/v1/work/item", params={"key": KEY}, headers=auth(DEV)).status_code == 404
    owner = user_hash(db, "owner@example.com")
    ch.rows["item_sessions"] = [
        {"session_id": "sess-a", "at": "2026-10-18 09:00:00", "item_key": KEY, "cleared": 0}
    ]
    ch.rows["item_events"] = [event_row("2026-10-18 09:01:00", "policy.decision", owner, verdict="allow")]
    # A developer without work.read sees only items they worked on themselves.
    assert client.get("/v1/work/item", params={"key": KEY}, headers=auth(DEV)).status_code == 404
    assert client.get("/v1/work/item", params={"key": ""}, headers=auth(DEV)).status_code == 422
