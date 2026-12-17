"""Append-only audit log (TEMPA-013)."""

import os
from collections.abc import Iterator

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.audit.__main__ import main as audit_cli
from tempa_api.db.models import AuditLog, ConfigVersion
from tests.auth_helpers import auth, entra_token
from tests.conftest import alembic_config

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])


def write(db: Session, n: int = 3) -> list[AuditLog]:
    rows = [
        audit.record(
            db, tenant_id="devleaps", actor=f"a{i}@example.com", action=audit.Action.LOGIN, details={"i": i}
        )
        for i in range(n)
    ]
    db.commit()
    return rows


def tamper(engine: Engine, sql: str) -> None:
    """Simulate someone with superuser rights bypassing the triggers."""
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(sql))


# --- append-only at the database level ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE audit_log SET actor = 'mallory'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ],
)
def test_database_rejects_changes(db: Session, owner_engine: Engine, sql: str) -> None:
    """The triggers stop even the table owner; tempa-api's app role has no such grant at all (TEMPA-172,
    tests/test_app_role.py)."""
    write(db, 1)
    with owner_engine.connect() as conn:
        conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(text(sql))
        conn.rollback()
    assert db.scalar(select(AuditLog.actor)) == "a0@example.com"


@pytest.fixture
def app_role(engine: Engine, database_url: str) -> Iterator[str]:
    role = "tempa_app_test"
    with engine.begin() as conn:
        conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        conn.execute(text(f"CREATE ROLE {role}"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
    cfg = alembic_config(database_url)
    os.environ["TEMPA_DB_APP_ROLE"] = role
    try:
        command.downgrade(cfg, "0001")
        command.upgrade(cfg, "head")
    finally:
        del os.environ["TEMPA_DB_APP_ROLE"]
    yield role
    with engine.begin() as conn:
        # Every grant to the role goes (the migrations' own and tempa_grant_app_role's, TEMPA-172).
        conn.execute(text(f"DROP OWNED BY {role}"))
        conn.execute(text(f"DROP ROLE {role}"))


def test_app_role_can_insert_and_read_but_not_change(engine: Engine, app_role: str) -> None:
    with engine.connect() as conn:
        conn.execute(text(f"SET ROLE {app_role}"))
        # Row-level security applies to the app role as to anyone else: it works inside a tenant (TEMPA-051).
        conn.execute(text("SELECT set_config('tempa.tenant_id', 'devleaps', true)"))
        conn.execute(
            text(
                "INSERT INTO audit_log (tenant_id, at, actor, action, channel, details, prev_hash, hash) "
                "VALUES ('devleaps', now(), 'x', 'auth.login', 'api', '{}', :g, 'h1')"
            ),
            {"g": audit.GENESIS},
        )
        assert conn.execute(text("SELECT count(*) FROM audit_log")).scalar() == 1
        with pytest.raises(DBAPIError, match="permission denied"):
            conn.execute(text("UPDATE audit_log SET actor = 'y'"))
        conn.rollback()


# --- hash chain -----------------------------------------------------------------------------------------


def test_rows_chain_to_the_previous_hash(db: Session) -> None:
    rows = write(db)
    assert rows[0].prev_hash == audit.GENESIS
    assert rows[1].prev_hash == rows[0].hash
    assert rows[2].prev_hash == rows[1].hash
    assert audit.verify(db) == audit.VerifyResult(ok=True, checked=3)


def test_verify_detects_an_edited_row(db: Session, engine: Engine) -> None:
    rows = write(db)
    tamper(engine, f"UPDATE audit_log SET details = '{{\"i\": 99}}' WHERE id = {rows[1].id}")
    db.expire_all()
    result = audit.verify(db)
    assert (result.ok, result.broken_at) == (False, rows[1].id)
    assert result.reason == "row content does not match its hash"


def test_verify_detects_a_removed_row(db: Session, engine: Engine) -> None:
    rows = write(db)
    tamper(engine, f"DELETE FROM audit_log WHERE id = {rows[1].id}")
    db.expire_all()
    result = audit.verify(db)
    assert (result.ok, result.broken_at) == (False, rows[2].id)
    assert result.reason == "prev_hash does not match the previous row"


def test_verify_command(
    db: Session, engine: Engine, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = write(db)
    assert audit_cli(["verify", "--database-url", database_url]) == 0
    assert "intact: 3 rows" in capsys.readouterr().out
    tamper(engine, f"UPDATE audit_log SET actor = 'mallory' WHERE id = {rows[0].id}")
    assert audit_cli(["verify", "--database-url", database_url]) == 1
    assert f"TAMPERED at row {rows[0].id}" in capsys.readouterr().err


# --- events ---------------------------------------------------------------------------------------------


def actions(db: Session) -> list[str]:
    return list(db.scalars(select(AuditLog.action).order_by(AuditLog.id)))


def test_login_and_role_change_are_logged(client: TestClient, published: ConfigVersion, db: Session) -> None:
    client.post("/v1/auth/login", headers=auth(LEAD))
    assert actions(db) == ["role.change", "auth.login"]
    change = db.scalar(select(AuditLog).where(AuditLog.action == "role.change"))
    assert change is not None
    assert change.target == "lead@example.com"
    assert change.details == {"added": ["team_lead@team-platform"], "removed": []}
    login = db.scalar(select(AuditLog).where(AuditLog.action == "auth.login"))
    assert login is not None and login.channel == "web"

    client.get("/v1/me", headers=auth(LEAD))  # same groups: no new role change
    client.get("/v1/me", headers=auth(entra_token("lead@example.com", [])))
    assert actions(db) == ["role.change", "auth.login", "role.change"]


def test_kill_list_changes_are_logged(client: TestClient, published: ConfigVersion, db: Session) -> None:
    body = {"kind": "skill", "name": "tdd-workflow", "reason": "rework spike"}
    assert client.post("/v1/kill-list", json=body, headers=auth(OWNER)).status_code == 201
    assert client.post("/v1/kill-list", json=body, headers=auth(OWNER)).status_code == 409
    listed = client.get("/v1/kill-list", headers=auth(OWNER)).json()["entries"]
    assert [(e["kind"], e["name"], e["by"]) for e in listed] == [
        ("skill", "tdd-workflow", "owner@example.com")
    ]
    assert client.delete("/v1/kill-list/skill/tdd-workflow", headers=auth(OWNER)).status_code == 204
    assert client.delete("/v1/kill-list/skill/tdd-workflow", headers=auth(OWNER)).status_code == 404
    assert [a for a in actions(db) if a.startswith("kill_list")] == ["kill_list.add", "kill_list.remove"]
    assert audit.verify(db).ok


def test_only_platform_owners_change_the_kill_list(client: TestClient, published: ConfigVersion) -> None:
    body = {"kind": "skill", "name": "x", "reason": "r"}
    assert client.post("/v1/kill-list", json=body, headers=auth(NL_ADMIN)).status_code == 403
    assert client.post("/v1/kill-list", json=body, headers=auth(AUDITOR)).status_code == 403


# --- GET /v1/audit ----------------------------------------------------------------------------------------


@pytest.fixture
def entries(db: Session, published: ConfigVersion) -> None:
    for node in [
        None,
        ("devleaps", "opco-nl"),
        ("devleaps", "opco-nl", "team-data"),
        ("devleaps", "opco-sr"),
    ]:
        audit.record(
            db,
            tenant_id="devleaps",
            actor="system",
            action=audit.Action.DEVICE_REVOKE,
            target="-".join(node) if node else "tenant",
            node=node,
        )
    db.commit()


def targets(client: TestClient, token: str, **params: str) -> list[str]:
    response = client.get("/v1/audit", headers=auth(token), params={"action": "device.revoke", **params})
    assert response.status_code == 200, response.text
    return [e["target"] for e in response.json()["entries"]]


def test_auditor_on_tenant_sees_everything(client: TestClient, entries: None) -> None:
    assert targets(client, AUDITOR) == [
        "devleaps-opco-sr",
        "devleaps-opco-nl-team-data",
        "devleaps-opco-nl",
        "tenant",
    ]


def test_node_admin_sees_only_their_subtree(client: TestClient, entries: None) -> None:
    assert targets(client, NL_ADMIN) == ["devleaps-opco-nl-team-data", "devleaps-opco-nl"]


def test_team_lead_cannot_read_audit(client: TestClient, entries: None) -> None:
    assert client.get("/v1/audit", headers=auth(LEAD)).status_code == 403


def test_audit_filters_and_paging(client: TestClient, entries: None) -> None:
    assert targets(client, AUDITOR, node="opco-nl") == ["devleaps-opco-nl-team-data", "devleaps-opco-nl"]
    assert client.get("/v1/audit", headers=auth(NL_ADMIN), params={"node": "opco-sr"}).status_code == 403
    page = client.get(
        "/v1/audit", headers=auth(AUDITOR), params={"action": "device.revoke", "limit": 3}
    ).json()
    assert len(page["entries"]) == 3
    rest = client.get(
        "/v1/audit", headers=auth(AUDITOR), params={"action": "device.revoke", "before": page["next_before"]}
    ).json()
    assert [e["target"] for e in rest["entries"]] == ["tenant"]
    assert targets(client, AUDITOR, actor="nobody") == []
