import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from logging.config import fileConfig
from pathlib import Path
from typing import Any

from alembic import context
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, create_engine, text

from tempa_api.config import get_settings
from tempa_api.db.app_role import grant_connect
from tempa_api.db.models import Base
from tempa_api.db.rls import system_context
from tempa_api.modules import Module
from tempa_api.modules.loader import discover

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

TELEMETRY_TABLES = frozenset(
    {
        "telemetry_logs",
        "telemetry_spans",
        "telemetry_metrics",
        "telemetry_session_days",
        "telemetry_decision_days",
    }
)
"""The Postgres telemetry store's tables (migration 0065): partitioned, written with Core, not ORM models, so
`alembic check` leaves them out."""


def module_table(name: str) -> bool:
    """A module's own table (TEMPA-318): its version table `alembic_version_<id>`, or a table its migrations
    made, named after the module (`cloud_installations`). The core's models do not describe them."""
    if name.startswith("alembic_version_"):
        return True
    return any(name.startswith(f"{m.id}_") for m in discover() if m.migrations is not None)


def include_object(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    table = obj.table.name if type_ == "index" else name
    if type_ not in ("table", "index") or table is None:
        return True
    if reflected and table not in target_metadata.tables and module_table(table):
        return False  # `alembic check` compares the core's models only (docs/modules.md)
    return table not in TELEMETRY_TABLES


def url() -> str:
    # Tests pass the URL through the alembic config; everything else uses TEMPA_DATABASE_URL.
    return config.get_main_option("sqlalchemy.url") or get_settings().database_url


def run_migrations_offline() -> None:
    context.configure(
        url=url(), target_metadata=target_metadata, literal_binds=True, include_object=include_object
    )
    with context.begin_transaction():
        context.run_migrations()


ROLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def app_roles() -> list[str]:
    """The roles tempa-api connects as (TEMPA-172): `TEMPA_DB_APP_ROLE` in the init container, and the test
    suite's role from the alembic config."""
    named = [config.attributes.get("app_role"), os.environ.get("TEMPA_DB_APP_ROLE")]
    roles = list(dict.fromkeys(r for r in named if r))
    for role in roles:
        if not ROLE_NAME.match(role):
            raise ValueError(f"TEMPA_DB_APP_ROLE {role!r} is not a plain role name")
    return roles


def grant_app_roles(connection: Connection) -> None:
    """Every upgrade grants the app role again (migration 0044's `tempa_grant_app_role`), so a table a new
    migration adds is reachable for tempa-api at once, and CONNECT on the database, which a managed Postgres
    may revoke (only a warning when the migrating role may not grant it). Skipped below 0044, where the
    function is missing."""
    present = connection.scalar(text("SELECT to_regprocedure('tempa_grant_app_role(name)') IS NOT NULL"))
    if not present:
        return
    for role in app_roles():
        connection.execute(text("SELECT tempa_grant_app_role(:role)"), {"role": role})
        grant_connect(connection, role)


MIGRATION_LOCK = 0x7E3A_A1E0
"""Postgres advisory lock key (bigint form) held for the whole upgrade, so concurrent upgrades take turns."""


@contextmanager
def migration_lock(connection: Connection) -> Iterator[None]:
    """One upgrade at a time per database: every tempa-api replica's `migrate` init container runs `alembic
    upgrade head` on a rollout. The second waits here, then finds the schema at head and has nothing to do.

    A session-level lock, so it spans every transaction of the upgrade; released on the way out (and by
    Postgres when the connection drops, a killed init container).
    """
    connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": MIGRATION_LOCK})
    connection.commit()  # the lock outlives this transaction; alembic begins its own
    try:
        yield
    finally:
        if connection.in_transaction():
            connection.rollback()
        connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": MIGRATION_LOCK})
        connection.commit()


def upgrading_to_head() -> bool:
    """`alembic upgrade head` or `heads`: only then do the modules' migrations run (not for a downgrade, a
    stamp, `current`, `check` or an upgrade to one revision of the core)."""
    return context.get_context().opts.get("destination_rev") in ("head", "heads")


def run_module_migrations(connection: Connection, module: Module) -> None:
    """A module's revisions (TEMPA-318) up to their heads, in the module's own version table: the core's
    `alembic_version` never names a revision the core does not have, so removing a module leaves the core's
    upgrades working."""
    assert module.migrations is not None
    script = ScriptDirectory(str(Path(__file__).parent), version_locations=[str(module.migrations)])

    def upgrade(heads: Any, _: MigrationContext) -> Any:
        # What `alembic upgrade heads` hands its context; alembic has no public name for it.
        return script._upgrade_revs("heads", heads)

    migration = MigrationContext.configure(
        connection, opts={"version_table": module.version_table, "fn": upgrade, "script": script}
    )
    with Operations.context(migration):
        migration.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(url())
    with engine.connect() as connection, migration_lock(connection):
        context.configure(
            connection=connection, target_metadata=target_metadata, include_object=include_object
        )
        with context.begin_transaction(), system_context(connection, "migrations"):
            # Data-rewriting migrations must see every tenant's rows under FORCE ROW LEVEL SECURITY.
            context.run_migrations()
            if upgrading_to_head():
                for module in discover():
                    if module.migrations is not None:
                        run_module_migrations(connection, module)
            grant_app_roles(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
