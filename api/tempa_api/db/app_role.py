"""CONNECT on the database for tempa-api's role (TEMPA-172, TEMPA-227).

`tempa_grant_app_role` (migration 0044, replaced in 0053) grants the app role its rights on the schema, but
CONNECT is a right on the database, and a managed Postgres may revoke it: Scaleway's `none` privilege does.
So every upgrade also grants CONNECT (`migrations/env.py`), when the migrating role may: the database owner,
or a role holding CONNECT WITH GRANT OPTION. When it may not, the upgrade still succeeds and a warning says
who can grant it (docs/operations.md, Database roles).
"""

import logging

from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError

logger = logging.getLogger(__name__)

_GRANT = text("SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), CAST(:role AS name))")
_CAN_CONNECT = text("SELECT has_database_privilege(:role, current_database(), 'CONNECT')")
_WHO_MAY_GRANT = text(
    "SELECT current_database(), pg_get_userbyid(datdba), current_user, "
    "has_database_privilege(current_user, current_database(), 'CONNECT WITH GRANT OPTION') "
    "FROM pg_database WHERE datname = current_database()"
)


def grant_connect(connection: Connection, role: str) -> bool:
    """GRANT CONNECT ON DATABASE <current database> TO role, in a savepoint; True when the role may connect.

    Never raises for the grant itself: a role that may not connect is a warning for the operator, not a failed
    upgrade. Postgres refuses the grant (SQLSTATE 42501) when the current user holds no right on the
    database, and grants nothing, with only a notice, when it holds CONNECT without the grant option.
    """
    savepoint = connection.begin_nested()
    try:
        statement = connection.scalar(_GRANT, {"role": role})
        # The statement is built by format(%I) in Postgres; no_parameters keeps the driver off its `%`.
        connection.exec_driver_sql(str(statement), execution_options={"no_parameters": True})
    except DBAPIError as exc:
        savepoint.rollback()
        sqlstate = getattr(exc.orig, "sqlstate", None) or "unknown"
        _warn(connection, role, f"the grant failed (SQLSTATE {sqlstate}: {str(exc.orig).strip()})")
        return False
    savepoint.commit()
    if connection.scalar(_CAN_CONNECT, {"role": role}):
        return True
    _warn(connection, role, "nothing was granted")
    return False


def _warn(connection: Connection, role: str, why: str) -> None:
    database, owner, current, grantable = connection.execute(_WHO_MAY_GRANT).one()
    logger.warning(
        "Role %s may not connect to database %s: %s. The migrations run as %s, which %s CONNECT WITH GRANT "
        "OPTION; the database owner is %s. As the owner: GRANT CONNECT ON DATABASE %s TO %s "
        "(docs/operations.md, Database roles).",
        role,
        database,
        why,
        current,
        "holds" if grantable else "does not hold",
        owner,
        database,
        role,
    )
