"""Every upgrade grants the app role CONNECT on the database (TEMPA-227), when the migrating role may.

On dev, Scaleway's `none` privilege revoked the app role's CONNECT, so tempa-api failed with `permission
denied for database "tempa"` although the migrations had granted every table. The migrating role there is
the schema owner, which may or may not be allowed to grant CONNECT; when it is not, the upgrade must still
succeed and say who can.
"""

import logging
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import OperationalError

from tempa_api.db import app_role
from tests.conftest import OWNER_ROLE, alembic_config, role_url

ROLE = "zz_test_connect_role"
NO_RIGHTS = "zz_test_connect_no_rights"


def _drop_role(conn: Connection, role: str) -> None:
    if conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}):
        conn.execute(text(f"DROP OWNED BY {role}"))
        conn.execute(text(f"DROP ROLE {role}"))


def can_connect(engine: Engine, role: str) -> bool:
    with engine.connect() as conn:
        allowed = conn.scalar(
            text("SELECT has_database_privilege(:r, current_database(), 'CONNECT')"), {"r": role}
        )
    return bool(allowed)


def connects_as(engine: Engine, role: str) -> str:
    """Log in as the role for real, as tempa-api does."""
    role_engine = create_engine(role_url(engine.url.render_as_string(hide_password=False), role))
    try:
        with role_engine.connect() as conn:
            return str(conn.scalar(text("SELECT current_user")))
    finally:
        role_engine.dispose()


@pytest.fixture
def lacking_connect(engine: Engine, database_url: str) -> Iterator[str]:
    """A login role without CONNECT, as Scaleway's `none` privilege leaves it: not its own, not PUBLIC's."""
    database = engine.url.database
    with engine.begin() as conn:
        for role in (ROLE, NO_RIGHTS):
            _drop_role(conn, role)
        conn.execute(text(f"CREATE ROLE {ROLE} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{ROLE}'"))
        conn.execute(text(f"CREATE ROLE {NO_RIGHTS} NOLOGIN"))
        conn.execute(text(f'REVOKE ALL ON DATABASE "{database}" FROM PUBLIC, {ROLE}'))
    assert not can_connect(engine, ROLE)
    yield ROLE
    with engine.begin() as conn:
        conn.execute(
            text(f'REVOKE GRANT OPTION FOR CONNECT ON DATABASE "{database}" FROM {OWNER_ROLE} CASCADE')
        )
        conn.execute(text(f'GRANT CONNECT, TEMPORARY ON DATABASE "{database}" TO PUBLIC'))
        for role in (ROLE, NO_RIGHTS):
            _drop_role(conn, role)


class Recorder(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def warnings() -> Iterator[Recorder]:
    """The warnings of `tempa_api.db.app_role`. Recorded on its own logger, not with caplog: the alembic env's
    `fileConfig` replaces the root logger's handlers, pytest's included."""
    logger = logging.getLogger(app_role.__name__)
    recorder = Recorder()
    logger.addHandler(recorder)
    try:
        yield recorder
    finally:
        logger.removeHandler(recorder)


def upgrade_for(database_url: str, role: str) -> None:
    cfg = alembic_config(database_url)
    cfg.attributes["app_role"] = role
    command.upgrade(cfg, "head")


def database_owner(engine: Engine) -> str:
    with engine.connect() as conn:
        owner = conn.scalar(
            text("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()")
        )
    return str(owner)


def test_the_role_cannot_log_in_without_connect(engine: Engine, lacking_connect: str) -> None:
    with pytest.raises(OperationalError, match="CONNECT privilege"):
        connects_as(engine, lacking_connect)


def test_an_upgrade_grants_connect_when_the_migrating_role_may(
    engine: Engine, database_url: str, lacking_connect: str, warnings: Recorder
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(f'GRANT CONNECT ON DATABASE "{engine.url.database}" TO {OWNER_ROLE} WITH GRANT OPTION')
        )
    for _ in range(2):  # idempotent: the second upgrade finds it granted
        upgrade_for(database_url, lacking_connect)
        assert can_connect(engine, lacking_connect)
    assert connects_as(engine, lacking_connect) == lacking_connect
    assert warnings.records == []


def test_an_upgrade_without_the_grant_option_succeeds_and_warns(
    engine: Engine, database_url: str, lacking_connect: str, warnings: Recorder
) -> None:
    # The migrating role holds CONNECT but not its grant option: Postgres grants nothing, with only a notice.
    for _ in range(2):
        upgrade_for(database_url, lacking_connect)
    assert not can_connect(engine, lacking_connect)
    messages = [r.getMessage() for r in warnings.records if r.levelno == logging.WARNING]
    assert len(messages) == 2
    message = messages[0]
    assert f"Role {lacking_connect} may not connect" in message
    assert "nothing was granted" in message
    assert f"The migrations run as {OWNER_ROLE}, which does not hold CONNECT WITH GRANT OPTION" in message
    assert f"the database owner is {database_owner(engine)}" in message


def test_a_refused_grant_rolls_back_only_its_savepoint_and_warns(
    engine: Engine, lacking_connect: str, warnings: Recorder
) -> None:
    # A current user with no right on the database at all: Postgres refuses the grant with SQLSTATE 42501.
    with engine.connect() as conn:
        conn.execute(text(f"SET LOCAL ROLE {NO_RIGHTS}"))
        assert app_role.grant_connect(conn, lacking_connect) is False
        assert conn.scalar(text("SELECT current_user")) == NO_RIGHTS  # the transaction goes on
        conn.rollback()
    assert not can_connect(engine, lacking_connect)
    [record] = warnings.records
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert "SQLSTATE 42501" in message
    assert f"The migrations run as {NO_RIGHTS}, which does not hold" in message
    assert f"the database owner is {database_owner(engine)}" in message


def test_grant_connect_is_true_when_the_role_already_connects(engine: Engine, lacking_connect: str) -> None:
    with engine.begin() as conn:  # the superuser may grant
        assert app_role.grant_connect(conn, lacking_connect) is True
        assert app_role.grant_connect(conn, lacking_connect) is True
    assert connects_as(engine, lacking_connect) == lacking_connect
