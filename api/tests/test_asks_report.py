"""The asks report (#679): the suggestions' thresholds (pure), who reads the report and its CSV, and Draft
this change, which makes a tested draft and never publishes (real Postgres). The pairing and the ranking run
on real ClickHouse in tests/integration/test_asks.py."""

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, ConfigDraft, ConfigVersion, Tenant
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.services import asks_report, config_store
from tempa_api.services.asks_report import Thresholds, parse_shape, suggest
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tests.auth_helpers import auth, entra_token

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
DEV = entra_token("dev@example.com", ["grp-platform"])


def row(**counts: Any) -> dict[str, Any]:
    base = {
        "policies": ["tempa/default-decision"],
        "command_shape": "gh api",
        "tool_name": "Bash",
        "asks": 20,
        "previous_asks": 10,
        "approved": 20,
        "rejected": 0,
        "abandoned": 0,
        "pending": 0,
        "developers": 4,
        "approving_developers": 4,
        "teams": 2,
    }
    return base | counts


def kinds(r: dict[str, Any], open_requests: int = 0) -> list[str]:
    return [s.kind for s in suggest(r, open_requests)]


# --- thresholds ---------------------------------------------------------------------------------------------


def test_an_ask_approved_95_percent_by_enough_developers_is_an_allow() -> None:
    [allow] = suggest(row(approved=19, rejected=1), 0)
    assert allow.kind == "allow"
    assert allow.change == {
        "setting": "policy_exceptions",
        "command": "gh api:*",
        "waives": ["tempa/default-decision"],
    }


def test_just_below_the_rate_or_the_developers_is_no_allow() -> None:
    assert kinds(row(approved=18, rejected=2)) == []  # 90%
    assert kinds(row(approving_developers=2)) == []  # too few developers
    assert kinds(row(asks=9, approved=9)) == []  # too few asks
    assert kinds(row(approved=10, pending=10)) == ["allow"]  # pending asks do not count against it


def test_a_program_alone_or_a_path_outside_the_repo_is_a_narrower_allow() -> None:
    assert kinds(row(command_shape="curl")) == ["narrow_allow"]
    assert kinds(row(command_shape="cat path:home")) == ["narrow_allow"]
    assert kinds(row(command_shape="git add path:repo-relative")) == ["allow"]


def test_an_allow_is_only_drafted_where_an_exception_can_waive_the_rule() -> None:
    """Tempa's own rules (no profile, the MCP allowlist) and a call that is not one shell command."""
    [mine] = suggest(row(policies=["tempa/no-profile"]), 0)
    assert mine.kind == "allow" and mine.change is None
    [mcp] = suggest(row(command_shape="mcp:github:create_issue", tool_name="mcp__github__create_issue"), 0)
    assert mcp.change is None
    [chain] = suggest(row(command_shape="git add + git push"), 0)
    assert chain.change is None


def test_an_ask_rejected_or_abandoned_often_is_a_deny_with_guidance() -> None:
    [deny] = suggest(row(command_shape="git push", approved=8, rejected=6, abandoned=6), 0)
    assert deny.kind == "deny"
    assert deny.change == {"setting": "permissions", "deny": "Bash(git push:*)"}
    assert deny.guidance and "git push" in deny.guidance
    assert kinds(row(approved=11, rejected=9)) == []  # 45%: neither


def test_an_mcp_deny_is_its_permission_rule() -> None:
    r = row(command_shape="mcp:tempa/company-docs:fetch", tool_name="mcp__tempa__company-docs__fetch")
    [deny] = suggest(r | {"approved": 0, "rejected": 20}, 0)
    assert deny.change == {"setting": "permissions", "deny": "mcp__tempa__company-docs__fetch"}


def test_many_exception_requests_for_the_rule_are_worth_a_look() -> None:
    assert kinds(row(approved=10, rejected=10), open_requests=3) == ["deny", "review"]
    assert "review" not in kinds(row(approved=10, rejected=10), open_requests=2)


def test_the_thresholds_can_be_set() -> None:
    lenient = Thresholds(min_asks=1, allow_rate=0.5, min_developers=1)
    assert [
        s.kind for s in suggest(row(asks=2, approved=1, rejected=1, approving_developers=1), 0, lenient)
    ] == [
        "allow",
        "deny",
    ]


def test_a_shape_outside_the_format_is_not_read() -> None:
    assert parse_shape("gh api repos/x", "Bash") is None
    assert parse_shape("", "Bash") is None
    shape = parse_shape("kubectl get path:absolute", "Bash")
    assert shape is not None and shape.words == ("kubectl", "get") and shape.path == "absolute"


def test_the_rows_carry_the_approval_rate_and_the_trend() -> None:
    [r] = asks_report.report_rows(
        [row(approved=15, rejected=3, abandoned=2)], {"tempa/default-decision": ["x"]}
    )
    assert r["approval_rate"] == 0.75 and r["trend"] == 1.0
    assert r["exception_requests"] == {"open": 1, "ids": ["x"]}
    assert r["rule"] == "tempa/default-decision"


# --- the report ---------------------------------------------------------------------------------------------


class FakeClickHouse:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        self.calls.append((sql, params))
        return [row(), row(command_shape="git push", asks=12, approved=2, rejected=10, previous_asks=0)]


@pytest.fixture
def ch(app: FastAPI) -> FakeClickHouse:
    fake = FakeClickHouse()
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: fake)
    return fake


def test_the_report_reads_the_viewers_part_of_the_tree(
    client: TestClient, published: ConfigVersion, ch: FakeClickHouse
) -> None:
    response = client.get("/v1/guardrails/asks", params={"node": "devleaps"}, headers=auth(NL_ADMIN))
    assert response.status_code == 200, response.text
    body = response.json()
    # The node admin of opco-nl asked for the tenant: only their own subtree is counted.
    assert body["scopes"] == ["devleaps.opco-nl"]
    sql, params = ch.calls[-1]
    assert sql.startswith("-- query: asks_report") and params["paths"] == "['devleaps.opco-nl']"
    assert [r["command_shape"] for r in body["rows"]] == ["gh api", "git push"]
    assert [s["kind"] for s in body["rows"][1]["suggestions"]] == ["deny"]
    assert body["thresholds"]["allow_rate"] == 0.95


def test_a_developer_and_an_anonymous_caller_are_refused(
    client: TestClient, published: ConfigVersion, ch: FakeClickHouse
) -> None:
    assert client.get("/v1/guardrails/asks", headers=auth(DEV)).status_code == 403
    assert client.get("/v1/guardrails/asks").status_code == 401
    outside = client.get("/v1/guardrails/asks", params={"node": "opco-sr"}, headers=auth(LEAD))
    assert outside.status_code == 403


def test_the_report_as_csv(client: TestClient, published: ConfigVersion, ch: FakeClickHouse) -> None:
    response = client.get("/v1/guardrails/asks", params={"format": "csv"}, headers=auth(OWNER))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    lines = response.text.splitlines()
    assert lines[0].startswith("rule,command_shape,tool_name,asks,previous_asks,trend")
    assert lines[2].startswith("tempa/default-decision,git push,Bash,12,0,,2,10,0")


def test_without_clickhouse_the_report_is_unavailable(
    client: TestClient, published: ConfigVersion, app: FastAPI
) -> None:
    app.dependency_overrides[get_telemetry_store] = lambda: None
    assert client.get("/v1/guardrails/asks", headers=auth(OWNER)).status_code == 503


# --- draft this change --------------------------------------------------------------------------------------


def draft_body(**extra: Any) -> dict[str, Any]:
    return {
        "kind": "allow",
        "policy_ids": ["tempa/default-decision"],
        "command_shape": "terraform plan",
        "node": "team-platform",
    } | extra


def node_file(db: Session, draft: ConfigDraft) -> str:
    files = config_store.load(db, "devleaps", draft.bundle_id).files
    return next(f.data.decode() for f in files if f.path.endswith("team-platform/node.yaml"))


def live_id(db: Session) -> Any:
    return db.scalar(select(Tenant.live_config_version_id).where(Tenant.id == "devleaps"))


def test_draft_this_change_makes_a_tested_draft_and_publishes_nothing(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    live = live_id(db)
    response = client.post("/v1/guardrails/asks/draft", json=draft_body(), headers=auth(OWNER))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["change"] == {
        "setting": "policy_exceptions",
        "command": "terraform plan:*",
        "waives": ["tempa/default-decision"],
    }
    draft = db.get(ConfigDraft, uuid.UUID(body["draft"]["id"]))
    assert draft is not None and draft.status == "open" and draft.valid
    assert draft.origin is not None and draft.origin["source"] == "asks_report"
    assert "policy_exceptions" in node_file(db, draft) and "terraform plan:*" in node_file(db, draft)
    # Tested on the recorded shape: the draft allows what live asks about.
    [sample] = body["tests"]["samples"]
    assert sample["label"] == "terraform plan" and sample["node"] == "team-platform"
    assert sample["live"]["decision"] == "ask" and sample["draft"]["decision"] == "allow"
    assert sample["changed"] is True
    # Never published: the live version stays, and there is no publish in the audit log.
    db.expire_all()
    assert live_id(db) == live
    actions = {a.action for a in db.scalars(select(AuditLog))}
    assert "config.draft_create" in actions and "config.publish" not in actions


def test_a_narrower_command_can_be_given_for_an_allow(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    response = client.post(
        "/v1/guardrails/asks/draft",
        json=draft_body(command="terraform plan -lock=false"),
        headers=auth(OWNER),
    )
    assert response.status_code == 201, response.text
    assert response.json()["change"]["command"] == "terraform plan -lock=false"
    bad = client.post(
        "/v1/guardrails/asks/draft", json=draft_body(command="terraform plan; rm x"), headers=auth(OWNER)
    )
    assert bad.status_code == 400


def test_a_deny_drafts_a_permission_rule(client: TestClient, published: ConfigVersion, db: Session) -> None:
    response = client.post(
        "/v1/guardrails/asks/draft",
        json=draft_body(kind="deny", command_shape="git push path:repo-relative"),
        headers=auth(OWNER),
    )
    assert response.status_code == 201, response.text
    assert response.json()["change"] == {"setting": "permissions", "deny": "Bash(git push:*)"}
    draft = db.get(ConfigDraft, uuid.UUID(response.json()["draft"]["id"]))
    assert draft is not None and "Bash(git push:*)" in node_file(db, draft)


def test_only_config_editors_draft(client: TestClient, published: ConfigVersion, db: Session) -> None:
    for token in (LEAD, DEV, NL_ADMIN):
        assert (
            client.post("/v1/guardrails/asks/draft", json=draft_body(), headers=auth(token)).status_code
            == 403
        )
    assert client.post("/v1/guardrails/asks/draft", json=draft_body()).status_code == 401
    assert db.scalars(select(ConfigDraft)).all() == []


def test_a_change_no_config_can_express_is_refused(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    for body in (
        draft_body(policy_ids=["tempa/mcp-allowlist"]),
        draft_body(command_shape="git add + git push"),
        draft_body(kind="deny", command_shape="Write path:home", tool_name="Write"),
    ):
        assert client.post("/v1/guardrails/asks/draft", json=body, headers=auth(OWNER)).status_code == 422, (
            body
        )
    arguments = draft_body(command_shape="terraform plan -out=/tmp/x")
    assert client.post("/v1/guardrails/asks/draft", json=arguments, headers=auth(OWNER)).status_code == 400
    unknown = draft_body(node="no-such-team")
    assert client.post("/v1/guardrails/asks/draft", json=unknown, headers=auth(OWNER)).status_code == 404
    assert db.scalars(select(ConfigDraft)).all() == []
