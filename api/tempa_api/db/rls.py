"""Row-level security context (TEMPA-051): which tenant a database transaction may see.

Every tenant table has a Postgres policy (migration 0005) that only lets a transaction see and write the rows
of `current_setting('tempa.tenant_id')`, or every row when `tempa.system = on`. Both settings are
transaction-local (`set_config(..., true)`), so nothing leaks to the next transaction on a pooled connection,
and a transaction that sets neither sees no tenant rows and cannot write any (fail closed).

The settings come from the session, not from each query, so they cannot be forgotten: an `after_begin` hook
applies the session's context at the start of every transaction, and changing the context applies it to the
running transaction at once.

- `bind_tenant(session, tenant_id)`: the request's tenant, set by the auth dependency once the principal is
  known (and by trusted jobs that work for one known tenant, such as the home tenant's config ingest).
- `system_context(session, reason)`: trusted work that must see across tenants or before the tenant is known
  (authentication lookups, the device authorization flow, audit verification, migrations). Keep it short and
  rare; `tests/test_rls.py` lists every call site, so a new one gets reviewed.

The context lives in `session.info`, not in a contextvar: FastAPI runs sync dependencies and endpoints in
separate worker threads with copied contexts, so a contextvar set in the auth dependency would not reach the
endpoint. All of a request's dependencies share one session, so its info does.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, SessionTransaction

TENANT_SETTING = "tempa.tenant_id"
SYSTEM_SETTING = "tempa.system"
_TENANT_KEY = "tempa.rls.tenant"
_SYSTEM_KEY = "tempa.rls.system"
_APPLY = text(
    f"SELECT set_config('{TENANT_SETTING}', :tenant, true), set_config('{SYSTEM_SETTING}', :system, true)"
)


class TenantAlreadyBound(RuntimeError):
    """A session that works for one tenant was asked to work for another."""


def bound_tenant(session: Session) -> str | None:
    """The tenant this session works in, if any."""
    value = session.info.get(_TENANT_KEY)
    return value if isinstance(value, str) else None


def system_reason(session: Session) -> str | None:
    """Why this session currently runs in the system context, or None."""
    value = session.info.get(_SYSTEM_KEY)
    return value if isinstance(value, str) else None


def _apply(connection: Connection, tenant: str | None, system: bool) -> None:
    if connection.dialect.name != "postgresql":
        return
    connection.execute(_APPLY, {"tenant": tenant or "", "system": "on" if system else ""})


def _apply_now(session: Session) -> None:
    """Apply the session's context to the transaction that is already running (if one is)."""
    if session.in_transaction():
        _apply(session.connection(), bound_tenant(session), system_reason(session) is not None)


@event.listens_for(Session, "after_begin")
def _on_begin(session: Session, transaction: SessionTransaction, connection: Connection) -> None:
    _apply(connection, bound_tenant(session), system_reason(session) is not None)


def bind_tenant(session: Session, tenant_id: str) -> None:
    """From now on every transaction of `session` sees `tenant_id` only, the running one included.

    A session works for one tenant: binding it to another raises, so a mix-up fails loudly.
    """
    if not tenant_id:
        raise ValueError("tenant_id must not be empty")
    current = bound_tenant(session)
    if current == tenant_id:
        return
    if current is not None:
        raise TenantAlreadyBound(f"session already works for tenant {current!r}, not {tenant_id!r}")
    session.info[_TENANT_KEY] = tenant_id
    _apply_now(session)


def bind_connection(connection: Connection, tenant_id: str) -> None:
    """The running transaction of a Core connection sees `tenant_id` only: the Postgres telemetry store's own
    connections (TEMPA-329), which have no session. Transaction-local, like every binding here."""
    if not tenant_id:
        raise ValueError("tenant_id must not be empty")
    _apply(connection, tenant_id, False)


@contextmanager
def system_context(target: Session | Connection, reason: str) -> Iterator[None]:
    """Trusted work that sees every tenant's rows (`tempa.system = on`) for the duration of the block.

    The only way to set the system context. `reason` says why, in a few words; the call sites are listed in
    `tests/test_rls.py`. On leaving the block pending ORM changes are flushed (they were made with system
    rights) and the previous context applies again to the running transaction.
    """
    if not reason:
        raise ValueError("a system context needs a reason")
    if isinstance(target, Connection):
        _apply(target, None, True)
        try:
            yield
        finally:
            if target.in_transaction():
                _apply(target, None, False)
        return

    session = target
    previous: Any = session.info.get(_SYSTEM_KEY)
    session.info[_SYSTEM_KEY] = reason
    _apply_now(session)
    failed = False
    try:
        yield
        if session.in_transaction():
            session.flush()
    except BaseException:
        failed = True
        raise
    finally:
        if previous is None:
            session.info.pop(_SYSTEM_KEY, None)
        else:
            session.info[_SYSTEM_KEY] = previous
        try:
            _apply_now(session)
        except DBAPIError:
            # The transaction is aborted (the block failed in SQL): it can do nothing more until it is rolled
            # back, and the next transaction starts from the restored context.
            if not failed:
                raise
