from collections.abc import Iterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Engine, create_engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from tempa_api.config import Settings, SettingsDep
from tempa_api.db import rls  # noqa: F401  (registers the per-transaction tenant hook)

UTC_SESSION = "-c timezone=UTC"
"""Every session runs in UTC (#653): a timestamp comes back as +00:00 and a day taken from it is a UTC day,
whatever zone the server, the database or the role defaults to."""


def connection_options(url: str) -> str:
    """The URL's own libpq options, with the UTC session after them (a later -c wins)."""
    options = make_url(url).query.get("options", "")
    given = " ".join(options) if isinstance(options, tuple) else options
    return f"{given} {UTC_SESSION}".strip()


@lru_cache
def _engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True, connect_args={"options": connection_options(url)})


def get_engine(settings: Settings) -> Engine:
    return _engine(settings.database_url)


def get_session(settings: SettingsDep) -> Iterator[Session]:
    """A request's session. It starts without a tenant, so tenant tables are empty and read-only for it
    until the auth dependency binds the caller's tenant (`rls.bind_tenant`)."""
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    with factory() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]
