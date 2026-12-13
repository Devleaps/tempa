"""The audit log for auditors (TEMPA-275): several actions at once, a total counted on the server, the actors
in the viewer's scope, an export of the filtered entries and a chain check of a range.
Against real Postgres."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.audit import export
from tempa_api.db.models import AuditLog, ConfigVersion
from tests.auth_helpers import auth, entra_token
from tests.test_mcp_server import call

AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])

NL = ("devleaps", "opco-nl")
SR = ("devleaps", "opco-sr")
WEB_ACTIONS = Path(__file__).parents[2] / "web" / "src" / "lib" / "audit.ts"


@pytest.mark.skipif(not WEB_ACTIONS.exists(), reason="tempa-web is not in this checkout")
def test_tempa_web_names_every_action_in_one_group() -> None:
    """The action filter offers every action by a readable name, so a new action needs a name there too."""
    named = re.findall(r'\{ action: "([a-z_.]+)", label: "', WEB_ACTIONS.read_text())
    assert sorted(named) == sorted(str(a) for a in audit.Action)


def entry(db: Session, actor: str, action: audit.Action, node: tuple[str, ...] | None, i: int) -> AuditLog:
    return audit.record(
        db,
        tenant_id="devleaps",
        actor=actor,
        action=action,
        target=f"zz-test-auditors-{i}",
        node=node,
        details={"i": i},
    )


@pytest.fixture
def log(db: Session, published: ConfigVersion) -> list[AuditLog]:
    """Seven entries: three areas of actions, people in opco-nl, opco-sr and on the tenant."""
    rows = [
        entry(db, "nl-dev@example.com", audit.Action.LOGIN, NL, 0),
        entry(db, "nl-dev@example.com", audit.Action.DEVICE_REVOKE, NL, 1),
        entry(db, "sr-dev@example.com", audit.Action.LOGIN, SR, 2),
        entry(db, "sr-dev@example.com", audit.Action.CONFIG_ROLLBACK, SR, 3),
        entry(db, "owner@example.com", audit.Action.TENANT_SETTINGS_CHANGE, None, 4),
        entry(db, "nl-lead@example.com", audit.Action.CONFIG_ROLLBACK, NL, 5),
        entry(db, "nl-dev@example.com", audit.Action.LOGIN, NL, 6),
    ]
    db.commit()
    return rows


def get(client: TestClient, path: str, *, token: str = AUDITOR, **params: Any) -> Any:
    return client.get(path, headers=auth(token), params=params)


def ours(entries: list[dict[str, Any]]) -> list[str]:
    """The targets of this file's rows (signing in records entries of its own)."""
    return [e["target"] for e in entries if str(e["target"]).startswith("zz-test-auditors-")]


def tamper(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(sql))


# --- several actions at once, and the total ---------------------------------------------------------------


def test_two_actions_from_different_groups_return_both(client: TestClient, log: list[AuditLog]) -> None:
    page = get(client, "/v1/audit", action=["device.revoke", "config.rollback"]).json()
    assert ours(page["entries"]) == ["zz-test-auditors-5", "zz-test-auditors-3", "zz-test-auditors-1"]
    assert page["total"] == 3


def test_the_total_matches_the_rows_on_every_page(client: TestClient, log: list[AuditLog]) -> None:
    query: dict[str, Any] = {"action": ["auth.login", "config.rollback", "device.revoke"], "limit": 2}
    first = get(client, "/v1/audit", **query).json()
    seen, page = list(first["entries"]), first
    while page["next_before"]:
        page = get(client, "/v1/audit", before=page["next_before"], **query).json()
        assert page["total"] == first["total"]
        seen += page["entries"]
    assert first["total"] == len(seen) == 6
    assert get(client, "/v1/audit", token=NL_ADMIN, **query).json()["total"] == 4


# --- actor suggestions --------------------------------------------------------------------------------------


def test_actor_suggestions_are_the_people_of_the_whole_tenant_for_its_auditor(
    client: TestClient, log: list[AuditLog]
) -> None:
    actors = [a for a in get(client, "/v1/audit/actors").json()["actors"] if a.endswith("@example.com")]
    # Most recently active first.
    assert actors == ["nl-dev@example.com", "nl-lead@example.com", "owner@example.com", "sr-dev@example.com"]


def test_actor_suggestions_stay_inside_the_viewers_audit_scope(
    client: TestClient, log: list[AuditLog]
) -> None:
    actors = get(client, "/v1/audit/actors", token=NL_ADMIN).json()["actors"]
    assert "sr-dev@example.com" not in actors and "owner@example.com" not in actors
    assert {"nl-dev@example.com", "nl-lead@example.com"} <= set(actors)


def test_actor_suggestions_need_audit_read(client: TestClient, log: list[AuditLog]) -> None:
    assert get(client, "/v1/audit/actors", token=LEAD).status_code == 403
    assert client.get("/v1/audit/actors").status_code == 401


# --- the export of the filtered entries ---------------------------------------------------------------------


def exported(db: Session) -> AuditLog | None:
    return db.scalar(select(AuditLog).where(AuditLog.action == "audit.export").order_by(AuditLog.id.desc()))


@pytest.mark.parametrize("fmt", ["csv", "json", "jsonl"])
def test_the_export_holds_exactly_the_filtered_rows(
    client: TestClient, log: list[AuditLog], db: Session, fmt: str
) -> None:
    filters: dict[str, Any] = {"action": ["auth.login", "config.rollback"], "node": "opco-nl"}
    shown = get(client, "/v1/audit", **filters).json()
    response = get(client, "/v1/audit/export", format=fmt, **filters)
    assert response.status_code == 200, response.text
    assert "attachment" in response.headers["content-disposition"]
    rows = json.loads(response.text)["entries"] if fmt == "json" else export.parse(response.text)
    assert sorted(r["id"] for r in rows) == sorted(e["id"] for e in shown["entries"])
    assert [r["id"] for r in rows] == sorted(r["id"] for r in rows)  # oldest first
    assert response.headers["x-tempa-rows"] == str(shown["total"]) == "3"
    assert export.check(rows).ok  # every row's hash holds; a filtered export has gaps


def test_the_export_is_audited_and_never_part_of_itself(
    client: TestClient, log: list[AuditLog], db: Session
) -> None:
    response = get(
        client, "/v1/audit/export", format="json", action=["config.rollback"], actor="sr-dev@example.com"
    )
    body = json.loads(response.text)
    assert [e["id"] for e in body["entries"]] == [log[3].id]
    assert body["rows"] == 1 and body["next_after"] is None
    row = exported(db)
    assert row is not None and row.actor == "audit@example.com" and row.target == "devleaps"
    assert row.details == {
        "kind": "entries",
        "format": "json",
        "filters": ["action", "actor"],
        "after": 0,
        "rows": 1,
        "first": log[3].id,
        "last": log[3].id,
    }
    everything = json.loads(get(client, "/v1/audit/export", format="json").text)["entries"]
    assert row.id in [e["id"] for e in everything]
    assert everything[-1]["action"] == "audit.export"  # the newest export is not in its own file
    assert get(client, "/v1/audit", action=["audit.export"]).json()["total"] == 2


def test_the_export_pages_with_after_and_limit(client: TestClient, log: list[AuditLog]) -> None:
    filters: dict[str, Any] = {"action": ["auth.login"], "format": "json", "limit": 2}
    first = json.loads(get(client, "/v1/audit/export", **filters).text)
    assert first["rows"] == 2 and first["next_after"] == first["entries"][-1]["id"]
    rest = json.loads(get(client, "/v1/audit/export", after=first["next_after"], **filters).text)
    ids = [e["id"] for e in first["entries"] + rest["entries"]]
    assert set(ids) >= {log[0].id, log[2].id, log[6].id} and len(ids) == len(set(ids))


def test_the_export_stays_inside_the_viewers_scope(
    client: TestClient, log: list[AuditLog], db: Session
) -> None:
    rows = export.parse(get(client, "/v1/audit/export", token=NL_ADMIN).text)
    assert ours(rows) == [
        "zz-test-auditors-0",
        "zz-test-auditors-1",
        "zz-test-auditors-5",
        "zz-test-auditors-6",
    ]
    assert all(str(r["node_path"]).startswith("devleaps.opco_nl") for r in rows)
    before = exported(db)
    assert get(client, "/v1/audit/export", token=NL_ADMIN, node="opco-sr").status_code == 403
    assert get(client, "/v1/audit/export", token=LEAD).status_code == 403
    assert get(client, "/v1/audit/export", format="xml").status_code == 422
    assert exported(db) == before  # a refusal records nothing


# --- the chain check of a range -----------------------------------------------------------------------------


def verify(client: TestClient, first: int, last: int, token: str = AUDITOR) -> Any:
    return get(client, "/v1/audit/verify", token=token, first=first, last=last)


def test_an_intact_range_is_verified(client: TestClient, log: list[AuditLog]) -> None:
    result = verify(client, log[1].id, log[5].id).json()
    assert result["ok"] is True and result["checked"] == 5 and result["broken_at"] is None


def test_a_tampered_row_fails_the_check_at_that_row(
    client: TestClient, log: list[AuditLog], engine: Engine
) -> None:
    tamper(engine, f"UPDATE audit_log SET actor = 'mallory@example.com' WHERE id = {log[2].id}")
    result = verify(client, log[0].id, log[6].id).json()
    assert result == {
        "ok": False,
        "first": log[0].id,
        "last": log[6].id,
        "checked": 2,
        "broken_at": log[2].id,
        "outside_scope": False,
        "reason": "row content does not match its hash",
    }
    assert verify(client, log[3].id, log[6].id).json()["ok"] is True  # after the tampered row it links again


def test_a_row_removed_just_before_the_range_breaks_it(
    client: TestClient, log: list[AuditLog], engine: Engine
) -> None:
    tamper(engine, f"DELETE FROM audit_log WHERE id = {log[3].id}")
    result = verify(client, log[4].id, log[6].id).json()
    assert result["ok"] is False and result["broken_at"] == log[4].id
    assert result["reason"] == "prev_hash does not match the previous row"


def test_a_broken_row_outside_the_scope_is_reported_without_its_id(
    client: TestClient, log: list[AuditLog], engine: Engine
) -> None:
    tamper(engine, f"UPDATE audit_log SET details = '{{\"i\": 99}}' WHERE id = {log[3].id}")
    result = verify(client, log[1].id, log[5].id, token=NL_ADMIN).json()
    assert result["ok"] is False and result["broken_at"] is None and result["outside_scope"] is True


def test_the_mcp_tools_reach_the_same_endpoints(client: TestClient, log: list[AuditLog], db: Session) -> None:
    ok, page = call(client, AUDITOR, "get_audit", action=["device.revoke", "config.rollback"], limit=2)
    assert ok and page["total"] == 3 and len(page["entries"]) == 2
    ok, actors = call(client, NL_ADMIN, "list_audit_actors")
    assert ok and "sr-dev@example.com" not in actors["actors"]
    ok, checked = call(client, AUDITOR, "verify_audit_range", first=log[0].id, last=log[6].id)
    assert ok and checked["ok"] is True
    ok, exported_rows = call(client, AUDITOR, "export_audit_entries", action=["config.rollback"])
    assert ok and [e["id"] for e in exported_rows["entries"]] == [log[3].id, log[5].id]
    row = exported(db)
    assert row is not None and row.channel == "mcp"


def test_the_range_check_is_for_audit_readers(client: TestClient, log: list[AuditLog]) -> None:
    assert verify(client, log[0].id, log[1].id, token=LEAD).status_code == 403
    assert verify(client, log[1].id, log[0].id).status_code == 400
