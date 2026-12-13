"""Concurrent `alembic upgrade head` runs (every replica's `migrate` init container on a rollout) take turns
on the advisory lock in `migrations/env.py`: both succeed and the schema ends at head.

Runs in a throwaway database of its own, created and dropped here, so the shared test schema is never touched.
Each upgrade runs in a process of its own, as an init container does (alembic's `context` is per process).
"""

import multiprocessing
import time
import uuid
from collections.abc import Iterator, Sequence
from multiprocessing.process import BaseProcess

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, text

from tests.conftest import OWNER_ROLE, alembic_config, owner_url

MIGRATION_LOCK = 0x7E3A_A1E0
"""The key in `migrations/env.py`."""
DEADLINE_SECONDS = 120.0


def upgrade(url: str) -> None:
    command.upgrade(alembic_config(url), "head")


@pytest.fixture
def scratch_database(admin_engine: Engine, database_url: str) -> Iterator[str]:
    """An empty database owned by the owner role (`database_url` makes the roles); yields the owner's URL."""
    name = f"zz_test_migration_lock_{uuid.uuid4().hex[:8]}"
    autocommit = admin_engine.execution_options(isolation_level="AUTOCOMMIT")
    with autocommit.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}" OWNER {OWNER_ROLE}'))
    try:
        yield owner_url(admin_engine.url.set(database=name).render_as_string(hide_password=False))
    finally:
        with autocommit.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def waiting(conn: Connection) -> int:
    """Upgrades queued on the migration lock in this database."""
    count = conn.scalar(
        text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objsubid = 1 "
            "AND classid = 0 AND objid = :key "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        ),
        {"key": MIGRATION_LOCK},
    )
    conn.rollback()
    return int(count or 0)


def wait_until_queued(conn: Connection, upgrades: Sequence[BaseProcess], count: int) -> None:
    deadline = time.monotonic() + DEADLINE_SECONDS
    while waiting(conn) < count:
        assert all(p.is_alive() for p in upgrades), "an upgrade ended before it reached the lock"
        assert time.monotonic() < deadline, "the upgrades never queued on the migration lock"
        time.sleep(0.1)


def test_concurrent_upgrades_take_turns_and_both_succeed(scratch_database: str) -> None:
    spawn = multiprocessing.get_context("spawn")
    upgrades = [spawn.Process(target=upgrade, args=(scratch_database,)) for _ in range(2)]
    holder = create_engine(scratch_database)
    try:
        with holder.connect() as conn:
            # Hold the lock first, so both upgrades are surely running at the same time when it frees up.
            conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": MIGRATION_LOCK})
            conn.commit()
            for process in upgrades:
                process.start()
            wait_until_queued(conn, upgrades, 2)
            conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": MIGRATION_LOCK})
            conn.commit()
        for process in upgrades:
            process.join(DEADLINE_SECONDS)
        assert [p.exitcode for p in upgrades] == [0, 0]
        head = ScriptDirectory.from_config(alembic_config(scratch_database)).get_current_head()
        with holder.connect() as conn:
            assert list(conn.scalars(text("SELECT version_num FROM alembic_version"))) == [head]
            assert waiting(conn) == 0
            held = conn.scalar(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = :key"),
                {"key": MIGRATION_LOCK},
            )
            assert held == 0, "the migration lock was not released"
    finally:
        for process in upgrades:
            if process.is_alive():
                process.terminate()
        holder.dispose()
