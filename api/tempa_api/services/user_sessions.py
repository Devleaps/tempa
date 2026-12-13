"""Server-side state of Tempa's own sign-ins (TEMPA-229): revocable sessions, rotating refresh tokens and
login codes that work once on every replica.

Google, GitHub and e-mail sign-ins get Tempa-issued tokens (`auth/user_tokens.py`). They were stateless:
signing out deleted tempa-web's cookies, but a copied refresh token kept working until the sign-in ended
(12 hours), and a login code was "spent" in one process's memory only. Now:

- **a session** (`user_sessions`, one row per sign-in): its id is the `sid` claim of the access and refresh
  tokens. `POST /v1/auth/logout` revokes it; every request with an access token checks it, and a refresh of a
  revoked session is refused.
- **refresh rotation**: every refresh token carries a `jti`; the session keeps the current one. A refresh
  gives a new refresh token and the old one stops working; presenting an old one again (a copy is in use)
  revokes the whole session. Only the token the last rotation replaced is still answered, for a few seconds
  (`TEMPA_REFRESH_GRACE_SECONDS`), with the session's current refresh token: parallel requests of one browser.
- **spent login codes** (`spent_login_codes`): a code's `jti` is inserted when it is redeemed; a second
  redemption, on any replica, finds it.

Both tables are global (nobody is in a tenant when a code is redeemed; a session is the person's), so only the
system context reaches them. Rows are removed a day after they ended.
"""

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tempa_api.db.models import SpentLoginCode, UserSession
from tempa_api.db.rls import system_context

KEEP_AFTER_END = timedelta(days=1)


class SessionEnded(Exception):
    """The session is unknown, revoked or over: the person signs in again."""


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return secrets.token_urlsafe(24)


def start(session: Session, ends_at: int) -> str:
    """A new session that lasts until `ends_at` (epoch seconds); its id. Does not commit."""
    sid = new_id()
    with system_context(session, "user sessions: the sign-in's own session"):
        session.execute(delete(UserSession).where(UserSession.expires_at < now() - KEEP_AFTER_END))
        session.add(UserSession(sid=sid, expires_at=datetime.fromtimestamp(ends_at, UTC)))
        session.flush()
    return sid


def ensure_active(session: Session, sid: str) -> None:
    """SessionEnded unless the session exists and is not revoked."""
    with system_context(session, "user sessions: the sign-in's own session"):
        row = session.get(UserSession, sid)
        if row is None or row.revoked_at is not None:
            raise SessionEnded("you signed out, or the sign-in was ended; sign in again")


def rotate(session: Session, sid: str, presented: str | None, grace: timedelta = timedelta(0)) -> str:
    """The id of the session's next refresh token. `presented` is the `jti` of the refresh token being used:
    an older one than the session's current means a copy is in use, so the session is revoked
    (SessionEnded). Does not commit (a revocation is committed: it must stand).

    The exception is the token the last rotation replaced, for `grace` after that rotation: two requests of
    one browser refreshed at once, or the first answer never arrived. It gets the current id again, so both
    callers hold the same refresh token and nothing forks; an older token, or the same one later, is reuse."""
    with system_context(session, "user sessions: the sign-in's own session"):
        row = session.scalar(select(UserSession).where(UserSession.sid == sid).with_for_update())
        if row is None or row.revoked_at is not None:
            raise SessionEnded("you signed out, or the sign-in was ended; sign in again")
        if row.refresh_jti is not None and row.refresh_jti != presented:
            if _just_rotated(row, presented, grace):
                return row.refresh_jti
            row.revoked_at = now()
            session.commit()
            raise SessionEnded("this refresh token was already used: the sign-in is ended, sign in again")
        row.previous_refresh_jti = row.refresh_jti
        row.rotated_at = now()
        row.refresh_jti = new_id()
        session.flush()
        return row.refresh_jti


def _just_rotated(row: UserSession, presented: str | None, grace: timedelta) -> bool:
    """`presented` is the refresh token the session's last rotation replaced, at most `grace` ago."""
    if presented is None or presented != row.previous_refresh_jti or row.rotated_at is None:
        return False
    return now() - row.rotated_at <= grace and grace > timedelta(0)


def revoke(session: Session, sid: str) -> bool:
    """End the session (signing out); False when it was gone or ended already. Does not commit."""
    with system_context(session, "user sessions: the sign-in's own session"):
        row = session.get(UserSession, sid)
        if row is None or row.revoked_at is not None:
            return False
        row.revoked_at = now()
        session.flush()
        return True


def spend_code(session: Session, jti: str, expires_at: int) -> bool:
    """Record a login code as redeemed; False when it was redeemed before, on any replica. Commits, so a
    second redemption racing this one sees it."""
    with system_context(session, "user sessions: spent login codes"):
        session.execute(delete(SpentLoginCode).where(SpentLoginCode.expires_at < now() - KEEP_AFTER_END))
        inserted = session.execute(
            insert(SpentLoginCode)
            .values(jti=jti, expires_at=datetime.fromtimestamp(expires_at, UTC))
            .on_conflict_do_nothing(index_elements=["jti"])
            .returning(SpentLoginCode.jti)
        ).scalar()
        session.commit()
    return inserted is not None
