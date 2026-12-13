"""The restore drill (TEMPA-130): export, delete, restore and verify a fictional tenant, local Postgres only.

The drill never touches an existing database. On the local server it is given (docker, `localhost` only) it
creates a throwaway role (not a superuser, no BYPASSRLS, so row-level security applies as on dev and prd) and
a database owned by it, migrates it, seeds three fictional tenants (`zz-drill-home`, `zz-drill-acme`,
`zz-drill-globex`), then runs the operator's path on acme: export, suspend, delete, restore from the export.
It checks that acme's rows are back, that the other tenants did not change, and that every audit chain
verifies, times each step (the per-tenant RTO), writes a drill log (docs/operations/restore-drill-log.md) and
drops the database and the role.
"""

import json
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, make_url, select, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import Account, Device, KillListEntry, Member, Node, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.services import lifecycle
from tempa_api.services.config_store import bundle_from_files
from tempa_api.services.publish import Origin, publish_bundle
from tempa_api.services.tenant_restore import SKIPPED, Restored, restore_tenant

API_DIR = Path(__file__).resolve().parents[2]
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
HOME, ACME, GLOBEX = "zz-drill-home", "zz-drill-acme", "zz-drill-globex"
OPERATOR = "restore-drill@example.com"


class NotLocal(ValueError):
    """The drill runs against a local Postgres only."""


def local_url(url: str) -> URL:
    """The URL when it points at this machine over TCP, else NotLocal: never dev, prd or any remote server."""
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql":
        raise NotLocal("the drill needs a postgresql:// URL")
    if parsed.host not in LOCAL_HOSTS:
        where = parsed.host or "a socket"
        raise NotLocal(f"the drill runs against local docker Postgres only (localhost), not {where!r}")
    return parsed


@dataclass
class Step:
    name: str
    seconds: float
    ok: bool
    note: str = ""


@dataclass
class DrillReport:
    started_at: datetime
    server: str
    steps: list[Step] = field(default_factory=list)
    counts_before: dict[str, dict[str, int]] = field(default_factory=dict)
    counts_after: dict[str, dict[str, int]] = field(default_factory=dict)
    restored: Restored | None = None

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(s.ok for s in self.steps)

    @property
    def restore_seconds(self) -> float:
        return sum(s.seconds for s in self.steps if s.name == "restore")


class _NoTelemetry:
    """The drill's tenants send no telemetry; the delete's ClickHouse step has nothing to do."""

    def delete_tenant(self, tenant_id: str) -> None:
        return None


def _timed(report: DrillReport, name: str, action: Callable[[], str | None]) -> None:
    started = time.monotonic()
    try:
        note = action() or ""
        ok = True
    except Exception as exc:  # noqa: BLE001 - every failure is a failed drill step, reported
        note, ok = f"{type(exc).__name__}: {exc}", False
    report.steps.append(Step(name, round(time.monotonic() - started, 3), ok, note))
    if not ok:
        raise _Stop


class _Stop(Exception):
    pass


@contextmanager
def scratch_database(admin_url: URL) -> Iterator[URL]:
    """A new role and database on the local server, dropped afterwards; yields the role's URL."""
    suffix = secrets.token_hex(4)
    role, database, password = f"tempa_drill_{suffix}", f"tempa_drill_{suffix}", secrets.token_hex(16)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"CREATE DATABASE {database} OWNER {role}"))
        try:
            yield admin_url.set(username=role, password=password, database=database)
        finally:
            with admin.connect() as conn:
                conn.execute(text(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)"))
                conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
    finally:
        admin.dispose()


def migrate(url: URL) -> None:
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    command.upgrade(cfg, "head")


DRILL_CONFIG = {
    "standards/drill.md": "# Drill standard\n\nFictional content for the restore drill.\n",
}


def _config(tenant: str) -> dict[str, str]:
    tenant_yaml = (
        f"id: {tenant}\nname: Drill {tenant}\nsettings:\n  standards: {{ mode: extendable, add: [drill] }}\n"
    )
    return {"tenant.yaml": tenant_yaml, **DRILL_CONFIG}


def seed(engine: Engine) -> None:
    """Three fictional tenants with a published config, a person, a role, a device, a kill-list entry and
    audit entries each."""
    with (
        Session(engine, expire_on_commit=False) as session,
        system_context(session, "restore drill: fictional tenants"),
    ):
        for tenant in (HOME, ACME, GLOBEX):
            lifecycle.insert_tenant(session, tenant, f"Drill {tenant}", {})
            session.add(Account(email=f"dev@{tenant}.example", name="Drill Developer"))
        session.commit()
    for tenant in (HOME, ACME, GLOBEX):
        with Session(engine, expire_on_commit=False) as session:
            bind_tenant(session, tenant)
            origin = Origin(source="upload", ref=f"{tenant}-1", actor=OPERATOR)
            result = publish_bundle(session, tenant, bundle_from_files(_config(tenant)), origin)
            if not result.published:
                raise RuntimeError(f"the drill config of {tenant} did not validate: {result.issues}")
        with Session(engine, expire_on_commit=False) as session:
            with system_context(session, "restore drill: fictional tenants"):
                account = session.scalar(select(Account.id).where(Account.email == f"dev@{tenant}.example"))
            bind_tenant(session, tenant)
            node = session.scalar(select(Node).where(Node.tenant_id == tenant, Node.key == tenant))
            assert node is not None
            user = User(
                tenant_id=tenant, subject=f"drill-{tenant}", email=f"dev@{tenant}.example", account_id=account
            )
            session.add(user)
            session.flush()
            session.add(Member(user_id=user.id, node_id=node.id, role="platform_owner", source="manual"))
            session.add(Device(user_id=user.id, name=f"{tenant}-laptop"))
            session.add(
                KillListEntry(
                    tenant_id=tenant,
                    asset_kind="skill",
                    asset_name="old",
                    reason="drill",
                    created_by=OPERATOR,
                )
            )
            for i in range(5):
                audit.record(
                    session, tenant_id=tenant, actor=OPERATOR, action=audit.Action.LOGIN, target=str(i)
                )
            session.commit()


def verify_chains(engine: Engine) -> audit.VerifyResult:
    """Every tenant's audit chain in the scratch database (as `python -m tempa_api.audit verify` does)."""
    with (
        Session(engine, expire_on_commit=False) as session,
        system_context(session, "restore drill: fictional tenants"),
    ):
        return audit.verify(session)


def counts(engine: Engine, tenant: str) -> dict[str, int]:
    """Rows of `tenant` per tenant table, read through a session bound to it (what the tenant itself sees)."""
    with Session(engine, expire_on_commit=False) as session:
        bind_tenant(session, tenant)
        return {
            t.name: session.scalar(select(func.count()).select_from(t.model).where(t.rows_of(tenant))) or 0
            for t in lifecycle.TENANT_TABLES
        }


def run(admin_url: str, log: Callable[[str], None] = print) -> DrillReport:
    """The whole drill on a scratch database of the local server at `admin_url` (a superuser, to create the
    role and the database). Raises NotLocal for any other server."""
    server = local_url(admin_url)
    report = DrillReport(started_at=datetime.now(UTC), server=f"{server.host}:{server.port or 5432}")
    with scratch_database(server) as url:
        engine = create_engine(url)
        settings = Settings(database_url=url.render_as_string(hide_password=False), tenant_id=HOME)
        state: dict[str, Any] = {}
        try:
            _drill_steps(report, engine, settings, state)
        except _Stop:
            log(f"drill stopped at {report.steps[-1].name}: {report.steps[-1].note}")
        finally:
            engine.dispose()
    return report


def _drill_steps(report: DrillReport, engine: Engine, settings: Settings, state: dict[str, Any]) -> None:
    def rls_enforced() -> str:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            ).one()
        if row.rolsuper or row.rolbypassrls:
            raise RuntimeError("the drill role bypasses row-level security")
        return "role is no superuser and has no BYPASSRLS"

    def before() -> str:
        report.counts_before = {t: counts(engine, t) for t in (HOME, ACME, GLOBEX)}
        return f"{sum(report.counts_before[ACME].values())} rows in {ACME}"

    def export() -> str:
        with Session(engine, expire_on_commit=False) as session:
            bind_tenant(session, ACME)
            state["export"] = json.loads(b"".join(lifecycle.export_tenant(session, ACME, OPERATOR)))
        return f"{len(json.dumps(state['export']))} bytes"

    def delete() -> str:
        # As the operator's requests do: a session bound to the home tenant, where their audit entries go.
        with Session(engine, expire_on_commit=False) as session:
            bind_tenant(session, HOME)
            lifecycle.set_status(session, settings, ACME, "suspended", OPERATOR, "restore drill")
        with Session(engine, expire_on_commit=False) as session:
            bind_tenant(session, HOME)
            deleted = lifecycle.delete_tenant(session, settings, ACME, ACME, OPERATOR, _NoTelemetry())
        # The audit log and the tenant row go with the purge job (TEMPA-227); the drill's role is the owner.
        with Session(engine, expire_on_commit=False) as session:
            purged = lifecycle.purge_deleted_tenants(session, home=HOME, min_age=timedelta(0))
        if [p.tenant_id for p in purged if p.purged] != [ACME]:
            raise RuntimeError(f"the audit purge did not erase {ACME}: {purged}")
        left = sum(counts(engine, ACME).values())
        if left:
            raise RuntimeError(f"{left} rows of {ACME} left after the delete")
        return f"{sum(deleted.rows.values())} rows deleted"

    def restore() -> str:
        with Session(engine, expire_on_commit=False) as session:
            report.restored = restore_tenant(session, settings, state["export"], OPERATOR)
        return f"{sum(report.restored.rows.values())} rows written"

    def verify() -> str:
        report.counts_after = {t: counts(engine, t) for t in (HOME, ACME, GLOBEX)}
        problems = compare(report.counts_before, report.counts_after)
        chain = verify_chains(engine)
        if not chain.ok:
            problems.append(f"audit chain of {chain.tenant_id} broken at {chain.broken_at}: {chain.reason}")
        if problems:
            raise RuntimeError("; ".join(problems))
        return f"counts match, {chain.checked} audit rows verify in {chain.tenants} chains"

    def migrated() -> str:
        migrate(engine.url)
        return "schema at head"

    def seeded() -> str:
        seed(engine)
        return "3 fictional tenants"

    for name, action in (
        ("migrate", migrated),
        ("row-level security", rls_enforced),
        ("seed", seeded),
        ("count", before),
        ("export", export),
        ("delete", delete),
        ("restore", restore),
        ("verify", verify),
    ):
        _timed(report, name, action)


NOT_RESTORED = set(SKIPPED) | {t.name for t in lifecycle.TENANT_TABLES if not t.exported}


def compare(before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]) -> list[str]:
    """What differs from the expected outcome: acme as before (its audit log one restore entry longer, the
    tables an export does not carry empty), globex unchanged, the home tenant five entries longer (suspend,
    delete, the telemetry deletion, the audit purge and the restore)."""
    problems = []
    expected = {
        ACME: {
            name: 0 if name in NOT_RESTORED else n + (1 if name == "audit_log" else 0)
            for name, n in before[ACME].items()
        },
        GLOBEX: before[GLOBEX],
        HOME: before[HOME] | {"audit_log": before[HOME]["audit_log"] + 5},
    }
    for tenant, rows in expected.items():
        for name, n in rows.items():
            if after[tenant].get(name) != n:
                problems.append(f"{tenant}.{name}: expected {n}, found {after[tenant].get(name)}")
    return problems


def markdown(report: DrillReport) -> str:
    """The drill log, in the shape of docs/operations/restore-drill-log.md."""
    lines = [
        f"# Restore drill {report.started_at:%Y-%m-%d %H:%M} UTC",
        "",
        f"- Result: **{'PASS' if report.ok else 'FAIL'}**",
        f"- Where: local Postgres at {report.server} (scratch database, dropped afterwards)",
        f"- Per-tenant restore time (RTO measured): {report.restore_seconds:.1f} s",
        "- Data: fictional tenants only",
        "",
        "| Step | Seconds | Outcome | Note |",
        "|------|---------|---------|------|",
        *(f"| {s.name} | {s.seconds:.2f} | {'ok' if s.ok else 'FAILED'} | {s.note} |" for s in report.steps),
    ]
    if report.restored is not None:
        lines += ["", "Not restored (by design):", ""]
        lines += [f"- `{name}`: {why}" for name, why in sorted(report.restored.not_restored.items())]
        lines += [f"- warning: {w}" for w in report.restored.warnings]
    if report.counts_after:
        lines += ["", f"| Table | {ACME} before | {ACME} after |", "|---|---|---|"]
        lines += [
            f"| {name} | {report.counts_before[ACME][name]} | {report.counts_after[ACME][name]} |"
            for name in report.counts_before[ACME]
        ]
    return "\n".join(lines) + "\n"
