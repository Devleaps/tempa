"""My decisions and exception requests (TEMPA-278): own decisions only, approvers on the requester's node
only, one open request per rule and node (real Postgres), and a draft that allows the original call."""

import json
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigDraft, ExceptionRequest, User
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.services import config_store
from tempa_api.services.exception_requests import decision_id
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tests import telemetry_samples as s
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config

DEV = entra_token("dev@example.com", ["grp-platform"])
DATA = entra_token("data@example.com", ["grp-data"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
SR_ADMIN = entra_token("sr@example.com", ["grp-sr-admins"])
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
SALT = tenant_salt(s.PSEUDONYM_SECRET, "devleaps")
COMMAND = "pip list --outdated"
AT = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=123456)


class FakeClickHouse:
    """Returns every row it holds, whoever's: the API must keep only the caller's own."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.calls: list[dict[str, str]] = []
        self.sql: list[str] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        if not sql.startswith("-- query: my_decisions"):
            return []  # the overview's KPIs
        self.calls.append(params)
        self.sql.append(sql)
        return self.rows


@pytest.fixture
def ch(app: FastAPI, settings: Settings) -> FakeClickHouse:
    settings.telemetry_pseudonym_secret = SecretStr(s.PSEUDONYM_SECRET)
    fake = FakeClickHouse()
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: fake)
    return fake


def config(tmp_path: Path, *, lock_exceptions: bool = False) -> Path:
    """The fixture config with a node admin on opco-sr (elsewhere), optionally locking exceptions empty."""
    repo = tmp_path / ("locked" if lock_exceptions else "open")
    shutil.copytree(CONFIG_FIXTURE, repo)
    sr = repo / "nodes" / "opco-sr" / "node.yaml"
    sr.write_text(sr.read_text() + "groups:\n  - { id: grp-sr-admins, role: node_admin }\n")
    if lock_exceptions:
        tenant = repo / "tenant.yaml"
        tenant.write_text(
            tenant.read_text().replace("settings:\n", "settings:\n  policy_exceptions: { mode: locked }\n")
        )
    return repo


@pytest.fixture
def world(client: TestClient, db: Session, ch: FakeClickHouse, tmp_path: Path) -> dict[str, str]:
    publish_config(db, config(tmp_path), sha="exceptions")
    for token in (DEV, DATA, LEAD, NL_ADMIN, SR_ADMIN, OWNER):
        assert client.get("/v1/me", headers=auth(token)).status_code == 200
    return {email: hash_of(db, email) for email in ("dev@example.com", "data@example.com")}


def hash_of(db: Session, email: str) -> str:
    user = db.scalar(select(User).where(User.email == email))
    assert user is not None
    return pseudonymise(SALT, str(user.id))


def row(user: str, **extra: Any) -> dict[str, Any]:
    return {
        "at": AT.strftime("%Y-%m-%d %H:%M:%S.%f"),
        "session_id": f"sess-{user[:6]}",
        "node": "team-platform",
        "team": "team-platform",
        "harness": "claude-code",
        "tool_name": "Bash",
        "decision": "deny",
        "policy_ids": ["python_uv"],
        "user_hash": user,
    } | extra


def ask(client: TestClient, token: str, decision: dict[str, Any], **body: Any) -> Any:
    payload = {"decision": decision["id"], "at": decision["at"], "reason": "release hotfix"} | body
    return client.post("/v1/exception-requests", json=payload, headers=auth(token))


def my_decisions(client: TestClient, token: str) -> list[dict[str, Any]]:
    response = client.get("/v1/me/decisions", headers=auth(token))
    assert response.status_code == 200, response.text
    return list(response.json()["decisions"])


def requested(client: TestClient, ch: FakeClickHouse, world: dict[str, str], **body: Any) -> dict[str, Any]:
    ch.rows = [row(world["dev@example.com"])]
    [decision] = my_decisions(client, DEV)
    response = ask(client, DEV, decision, command="pip list:*", **body)
    assert response.status_code == 201, response.text
    return dict(response.json()["request"])


# --- my decisions -------------------------------------------------------------------------------------------


def test_my_decisions_lists_only_my_own_rows(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    ch.rows = [row(world["dev@example.com"]), row(world["data@example.com"], session_id="theirs")]
    decisions = my_decisions(client, DEV)
    assert [d["session"] for d in decisions] == [f"sess-{world['dev@example.com'][:6]}"]
    assert decisions[0] | {"id": "x"} == {
        "id": "x",
        "at": AT.isoformat(),
        "tool": "Bash",
        "decision": "deny",
        "policy_ids": ["python_uv"],
        "node": "team-platform",
        "team": "team-platform",
        "harness": "claude-code",
        "session": f"sess-{world['dev@example.com'][:6]}",
        "policy_reason": None,
        "exception": True,
        "reason": "Your team's python_uv policy denied this call.",
        "request": None,
    }
    assert ch.calls[0]["user"] == world["dev@example.com"]
    assert world["data@example.com"] not in json.dumps(decisions)


def test_my_decisions_show_the_reason_the_harness_showed(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    """TEMPA-259: the policy's reason from the decision log (the CLI keeps it without paths or quoted
    values), trimmed and capped; a row from an older CLI has none. Why in words (TEMPA-258) stays."""
    me = world["dev@example.com"]
    ch.rows = [
        row(me, reason="  uv pip is not allowed; use uv add  "),
        row(me, session_id="older", reason=""),
        row(me, session_id="long", reason="x" * 1000),
    ]
    decisions = my_decisions(client, DEV)
    reasons = [d["policy_reason"] for d in decisions]
    assert reasons[:2] == ["uv pip is not allowed; use uv add", None]
    assert len(reasons[2]) == 300
    assert decisions[0]["reason"] == "Your team's python_uv policy denied this call."


def test_my_decisions_read_the_reason_from_tempa_policy_decision_events(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    my_decisions(client, DEV)
    sql = ch.sql[0]
    assert "FROM events" in sql
    assert "event = 'policy.decision'" in sql
    assert "attributes['decision_reason'] AS reason" in sql
    assert "user_hash = {user:String}" in sql


def test_my_decisions_needs_a_sign_in_and_clickhouse(
    client: TestClient, app: FastAPI, world: dict[str, str]
) -> None:
    assert client.get("/v1/me/decisions").status_code == 401
    app.dependency_overrides[get_telemetry_store] = lambda: None
    assert client.get("/v1/me/decisions", headers=auth(DEV)).status_code == 503


def test_rules_tempa_itself_enforces_cannot_be_excepted(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    ch.rows = [row(world["dev@example.com"], tool_name="mcp__other__x", policy_ids=["tempa/mcp-allowlist"])]
    [decision] = my_decisions(client, DEV)
    assert decision["exception"] is False
    assert ask(client, DEV, decision).status_code == 422


# --- asking -------------------------------------------------------------------------------------------------


def test_a_developer_can_ask_only_for_their_own_decision(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    theirs = row(world["data@example.com"])
    ch.rows = [theirs]
    forged = {"id": decision_id(theirs), "at": AT.isoformat()}
    assert ask(client, DEV, forged).status_code == 404
    assert ask(client, DATA, forged).status_code == 201


def test_asking_again_returns_the_open_request(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], db: Session
) -> None:
    first = requested(client, ch, world)
    [decision] = my_decisions(client, DEV)
    assert decision["request"] == {"id": first["id"], "status": "open"}
    again = ask(client, DEV, decision, reason="please")
    assert again.status_code == 200
    assert again.json() == {"created": False, "request": first}
    assert db.scalar(select(ExceptionRequest).where(ExceptionRequest.id == first["id"])) is not None
    assert len(db.scalars(select(ExceptionRequest)).all()) == 1


def test_the_partial_unique_index_allows_one_open_request_per_rule_and_node(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], db: Session
) -> None:
    first = requested(client, ch, world)
    stored = db.get(ExceptionRequest, uuid.UUID(first["id"]))
    assert stored is not None
    fields = {c.name: getattr(stored, c.key) for c in ExceptionRequest.__table__.columns if c.name != "id"}
    db.add(ExceptionRequest(**fields))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
    # Closed requests do not count: after a withdrawal the same rule can be asked for again.
    assert client.post(f"/v1/exception-requests/{first['id']}/withdraw", headers=auth(DEV)).status_code == 200
    [decision] = my_decisions(client, DEV)
    assert ask(client, DEV, decision).status_code == 201


def test_nothing_from_the_command_is_stored_beyond_the_decision_log(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], db: Session
) -> None:
    secret = "ghp_" + "x" * 36
    # Whatever else a row might carry, only the decision log's fields are read.
    ch.rows = [row(world["dev@example.com"], command=f"curl -H 'token {secret}'", input={"command": secret})]
    [decision] = my_decisions(client, DEV)
    assert secret not in json.dumps(decision)
    smuggled = ask(client, DEV, decision, input={"command": secret})
    assert smuggled.status_code == 422  # unknown fields are refused, not stored
    assert ask(client, DEV, decision, command=f"curl -H 'token {secret}'").status_code == 400
    created = ask(client, DEV, decision)
    assert created.status_code == 201
    stored = db.scalars(select(ExceptionRequest)).one()
    values = json.dumps({c.name: str(getattr(stored, c.key)) for c in ExceptionRequest.__table__.columns})
    assert secret not in values
    assert stored.command is None and stored.tool == "Bash" and stored.policy_ids == ["python_uv"]
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "exception.request")).one()
    assert audit.details == {"tool": "Bash", "policy_ids": ["python_uv"], "request_node": "team-platform"}


# --- the inbox and deciding ------------------------------------------------------------------------------


def test_only_approvers_on_the_requesters_node_see_and_decide(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    request = requested(client, ch, world)
    for token in (LEAD, NL_ADMIN, OWNER):
        body = client.get("/v1/exception-requests", headers=auth(token)).json()
        assert body["open"] == 1 and [r["id"] for r in body["requests"]] == [request["id"]]
        assert body["requests"][0]["requester"] == "Dev"
    for token in (SR_ADMIN, DEV, DATA):
        assert client.get("/v1/exception-requests", headers=auth(token)).json() == {"open": 0, "requests": []}
    for token in (SR_ADMIN, DEV):
        path = f"/v1/exception-requests/{request['id']}"
        assert client.post(f"{path}/decline", json={"reason": "no"}, headers=auth(token)).status_code == 403
        assert client.post(f"{path}/draft", json={}, headers=auth(token)).status_code == 403


def test_the_overview_counts_what_the_inbox_lists(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    requested(client, ch, world)
    for token, count in ((LEAD, 1), (NL_ADMIN, 1), (OWNER, 1), (SR_ADMIN, 0)):
        body = client.get("/v1/overview", headers=auth(token)).json()
        assert body["exception_requests"] == {"open": count}
        assert client.get("/v1/exception-requests", headers=auth(token)).json()["open"] == count


def test_decline_takes_a_reason_the_requester_sees(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], db: Session
) -> None:
    request = requested(client, ch, world)
    path = f"/v1/exception-requests/{request['id']}"
    assert client.post(f"{path}/decline", json={"reason": " "}, headers=auth(LEAD)).status_code == 400
    assert client.post(f"{path}/decline", json={"reason": "use a PR"}, headers=auth(LEAD)).status_code == 200
    [mine] = client.get("/v1/me/exception-requests", headers=auth(DEV)).json()["requests"]
    assert (mine["status"], mine["decline_reason"], mine["decided_by"]) == (
        "declined",
        "use a PR",
        "lead@example.com",
    )
    assert client.post(f"{path}/decline", json={"reason": "again"}, headers=auth(LEAD)).status_code == 409
    assert client.post(f"{path}/withdraw", headers=auth(DEV)).status_code == 409
    actions = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert actions[-1] == "exception.decline"


def test_only_the_requester_withdraws(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], db: Session
) -> None:
    request = requested(client, ch, world)
    path = f"/v1/exception-requests/{request['id']}/withdraw"
    assert client.post(path, headers=auth(LEAD)).status_code == 404
    response = client.post(path, headers=auth(DEV))
    assert response.status_code == 200 and response.json()["request"]["status"] == "withdrawn"
    assert (
        db.scalars(select(AuditLog).where(AuditLog.action == "exception.withdraw")).one().actor
        == "dev@example.com"
    )


def test_make_a_draft_whose_preview_allows_the_original_call(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str], db: Session
) -> None:
    request = requested(client, ch, world)
    response = client.post(f"/v1/exception-requests/{request['id']}/draft", json={}, headers=auth(LEAD))
    assert response.status_code == 201, response.text
    made = response.json()["request"]
    assert made["status"] == "drafted" and made["draft"]["node"] == "team-platform"
    draft = db.get(ConfigDraft, uuid.UUID(made["draft"]["id"]))
    assert (
        draft is not None
        and draft.valid
        and draft.origin == {"source": "exception_request", "request": request["id"]}
    )
    assert draft.created_by == "lead@example.com"

    node = config_store.load(db, "devleaps", draft.bundle_id).files
    text = next(f.data.decode() for f in node if f.path.endswith("team-platform/node.yaml"))
    assert "policy_exceptions" in text and "pip list:*" in text and request["id"] in text

    preview = client.post(
        f"/v1/config/drafts/{draft.id}/preview",
        json={"node": "team-platform", "tool": "Bash", "input": {"command": COMMAND}},
        headers=auth(OWNER),
    ).json()
    assert preview["explain"]["live"]["decision"] == "deny"
    assert preview["explain"]["draft"]["decision"] == "allow"
    assert preview["explain"]["draft"]["policy_ids"] == ["tempa/exception", "python_uv"]
    # Another call the policy denies stays denied: the exception covers its command only.
    other = client.post(
        f"/v1/config/drafts/{draft.id}/preview",
        json={"node": "team-platform", "tool": "Bash", "input": {"command": "pip list; rm x"}},
        headers=auth(OWNER),
    ).json()
    assert other["explain"]["draft"]["decision"] == "deny"
    # The normal approval: the lead is the draft's editor, so someone else approves it (TEMPA-088).
    assert draft.editors == ["lead@example.com"]
    actions = {a.action for a in db.scalars(select(AuditLog))}
    assert {"exception.request", "exception.draft", "config.draft_create"} <= actions
    [mine] = client.get("/v1/me/exception-requests", headers=auth(DEV)).json()["requests"]
    assert mine["draft"]["status"] == "open"


def test_a_draft_goes_only_where_the_approver_approves(
    client: TestClient, ch: FakeClickHouse, world: dict[str, str]
) -> None:
    request = requested(client, ch, world)
    path = f"/v1/exception-requests/{request['id']}/draft"
    assert client.post(path, json={"node": "team-data"}, headers=auth(LEAD)).status_code == 403
    assert client.post(path, json={"command": "pip list; id"}, headers=auth(LEAD)).status_code == 400
    assert client.post(path, json={"waives": ["tempa/mcp-allowlist"]}, headers=auth(LEAD)).status_code == 400
    # A node admin above may put it higher up, within their scope.
    response = client.post(path, json={"node": "dept-delivery"}, headers=auth(NL_ADMIN))
    assert response.status_code == 201 and response.json()["request"]["draft"]["node"] == "dept-delivery"


def test_a_locked_empty_setting_refuses_the_draft(
    client: TestClient, ch: FakeClickHouse, db: Session, tmp_path: Path, world: dict[str, str]
) -> None:
    request = requested(client, ch, world)
    publish_config(db, config(tmp_path, lock_exceptions=True), sha="locked")
    response = client.post(f"/v1/exception-requests/{request['id']}/draft", json={}, headers=auth(LEAD))
    assert response.status_code == 422
    assert "policy_exceptions is locked" in response.json()["detail"]
    assert db.scalars(select(ConfigDraft)).all() == []
    assert db.get(ExceptionRequest, uuid.UUID(request["id"])).status == "open"  # type: ignore[union-attr]
