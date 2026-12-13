"""Only the purge job can erase a deleted tenant's audit log (TEMPA-227, review 2026-11-07 S17, T-DB-9).

tempa-api connects as the app role. It may mark a tenant `deleting` (the operator's delete does), but it can
neither run the purge nor delete audit rows by setting the purge mark itself. The purge job connects as the
schema owner (`python -m tempa_api.audit purge`) and erases the log of a tenant that has been `deleting` for a
while and whose other rows are gone, together with its `tenants` row.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.audit.__main__ import main as audit_main
from tempa_api.db.models import AuditLog, Node, Tenant
from tempa_api.services import lifecycle

PREFIX = "zz-test-purge-job"
GONE = f"{PREFIX}-gone"
KEPT = f"{PREFIX}-kept"


@pytest.fixture
def tenants(db: Session) -> Iterator[None]:
    """Two tenants with two audit rows each; GONE is being deleted (its other rows are already gone)."""
    for tenant in (GONE, KEPT):
        db.add(Tenant(id=tenant, name=tenant))
        db.flush()
        for _ in range(2):
            audit.record(db, tenant_id=tenant, actor="a@example.com", action=audit.Action.LOGIN)
    db.commit()
    db.execute(update(Tenant).where(Tenant.id == GONE).values(status="deleting"))
    db.commit()
    yield


def audit_count(db: Session, tenant: str) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.tenant_id == tenant)) or 0)


def run_as_owner(
    owner_engine: Engine, sql: str, params: dict[str, object] | None = None
) -> list[tuple[object, ...]]:
    with owner_engine.begin() as conn:
        conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
        return [tuple(r) for r in conn.execute(text(sql), params or {})]


def backdate(admin_engine: Engine, tenant: str, hours: int) -> None:
    """As the superuser in replica mode (no triggers): the passing of time, not something the app can do."""
    with admin_engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            text("UPDATE tenants SET status_changed_at = now() - make_interval(hours => :h) WHERE id = :t"),
            {"h": hours, "t": tenant},
        )


# --- the app role cannot purge ----------------------------------------------------------------------------


def test_the_app_role_cannot_delete_audit_rows_by_setting_the_purge_mark(tenants: None, db: Session) -> None:
    db.execute(text("SELECT set_config('tempa.audit_purge', :t, true)"), {"t": GONE})
    with pytest.raises(DBAPIError, match="permission denied"):
        db.execute(text("DELETE FROM audit_log WHERE tenant_id = :t"), {"t": GONE})
    db.rollback()
    assert audit_count(db, GONE) == 2


@pytest.mark.parametrize(
    "sql", ["SELECT purge_tenant_audit_log(:t)", "SELECT * FROM purge_deleted_tenants(interval '0')"]
)
def test_the_app_role_cannot_run_the_purge(tenants: None, db: Session, sql: str) -> None:
    with pytest.raises(DBAPIError, match="permission denied for function"):
        db.execute(text(sql), {"t": GONE})
    db.rollback()
    assert audit_count(db, GONE) == 2


def test_the_app_role_has_no_execute_on_the_purge_functions(app_engine: Engine) -> None:
    with app_engine.connect() as conn:
        for fn in ("purge_tenant_audit_log(text)", "purge_deleted_tenants(interval)"):
            can = conn.scalar(text("SELECT has_function_privilege(current_user, :f, 'EXECUTE')"), {"f": fn})
            assert can is False, fn


def test_the_owner_cannot_delete_audit_rows_by_setting_the_purge_mark(
    tenants: None, db: Session, owner_engine: Engine
) -> None:
    """The mark only counts inside `purge_tenant_audit_log`: set by hand it is refused even for the owner."""
    with owner_engine.connect() as conn:
        conn.execute(text("SELECT set_config('tempa.system', 'on', true)"))
        conn.execute(text("SELECT set_config('tempa.audit_purge', :t, true)"), {"t": GONE})
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(text("DELETE FROM audit_log WHERE tenant_id = :t"), {"t": GONE})
        conn.rollback()
    assert audit_count(db, GONE) == 2


def test_the_app_role_cannot_backdate_a_status_change(tenants: None, db: Session) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=30)
    db.execute(update(Tenant).where(Tenant.id == GONE).values(status_changed_at=long_ago))
    db.commit()
    db.expire_all()
    changed = db.scalar(select(Tenant.status_changed_at).where(Tenant.id == GONE))
    assert changed is not None and changed > datetime.now(UTC) - timedelta(minutes=5)


def test_a_new_tenant_that_is_not_active_gets_the_time_of_now(db: Session) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=30)
    db.add(Tenant(id=GONE, name=GONE, status="deleting", status_changed_at=long_ago))
    db.commit()
    db.expire_all()
    changed = db.scalar(select(Tenant.status_changed_at).where(Tenant.id == GONE))
    assert changed is not None and changed > datetime.now(UTC) - timedelta(minutes=5)


# --- the purge job ----------------------------------------------------------------------------------------


def test_the_job_purges_a_deleting_tenant_and_nothing_else(
    tenants: None, db: Session, owner_engine: Engine
) -> None:
    rows = run_as_owner(owner_engine, "SELECT * FROM purge_deleted_tenants(interval '0')")
    assert rows == [(GONE, 2, True)]
    assert audit_count(db, GONE) == 0
    assert db.get(Tenant, GONE) is None
    assert audit_count(db, KEPT) == 2
    assert audit.verify(db).ok


def test_the_job_waits_for_the_minimum_age(
    tenants: None, db: Session, owner_engine: Engine, admin_engine: Engine
) -> None:
    assert run_as_owner(owner_engine, "SELECT * FROM purge_deleted_tenants(interval '24 hours')") == []
    assert audit_count(db, GONE) == 2
    backdate(admin_engine, GONE, hours=25)
    assert run_as_owner(owner_engine, "SELECT * FROM purge_deleted_tenants(interval '24 hours')") == [
        (GONE, 2, True)
    ]


def test_a_tenant_with_rows_left_keeps_its_audit_log(
    tenants: None, db: Session, owner_engine: Engine
) -> None:
    """A live tenant someone marked `deleting` (or a delete that did not finish): its rows are still there, so
    the `tenants` delete fails and rolls its audit purge back."""
    db.add(Node(tenant_id=GONE, key="root", kind="tenant", name="Root", path=GONE.replace("-", "_")))
    db.commit()
    rows = run_as_owner(owner_engine, "SELECT * FROM purge_deleted_tenants(interval '0')")
    assert rows == [(GONE, 0, False)]
    assert audit_count(db, GONE) == 2
    assert db.get(Tenant, GONE) is not None


def test_the_job_needs_the_system_context(tenants: None, db: Session, owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="system context"):
            conn.execute(text("SELECT * FROM purge_deleted_tenants(interval '0')"))
        conn.rollback()
    assert audit_count(db, GONE) == 2


def test_the_purge_service_records_what_it_erased_in_the_home_tenant(
    tenants: None, db: Session, owner_engine: Engine
) -> None:
    db.add(Tenant(id="devleaps", name="Devleaps"))
    db.commit()
    with Session(owner_engine) as session:
        purged = lifecycle.purge_deleted_tenants(session, home="devleaps", min_age=timedelta(0))
    assert purged == [lifecycle.Purged(GONE, 2, True)]
    [row] = db.scalars(
        select(AuditLog).where(AuditLog.tenant_id == "devleaps", AuditLog.action == "tenant.audit_purge")
    ).all()
    assert row.target == GONE and row.details == {"audit_rows": 2}
    assert audit.verify(db).ok


def test_the_cli_purges_with_the_owner_url(
    tenants: None, db: Session, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    db.add(Tenant(id="devleaps", name="Devleaps"))
    db.commit()
    code = audit_main(["purge", "--database-url", database_url, "--home", "devleaps", "--min-age-hours", "0"])
    assert code == 0
    assert f"{GONE}: 2 audit row(s) erased" in capsys.readouterr().out
    assert audit_count(db, GONE) == 0


def test_the_cli_fails_when_a_tenant_could_not_be_purged(
    tenants: None, db: Session, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    db.add(Tenant(id="devleaps", name="Devleaps"))
    db.add(Node(tenant_id=GONE, key="root", kind="tenant", name="Root", path=GONE.replace("-", "_")))
    db.commit()
    code = audit_main(["purge", "--database-url", database_url, "--home", "devleaps", "--min-age-hours", "0"])
    assert code == 1
    assert "rows of the tenant are left" in capsys.readouterr().err
