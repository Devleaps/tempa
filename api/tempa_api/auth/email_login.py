"""E-mail sign-in (TEMPA-063): a one-time link and a 6-digit code by mail; owning the mailbox is the proof.

The person enters an address; tempa-api stores an `EmailLogin` row and, only when the address can reach a
tenant, mails a link and a code valid `TTL_SECONDS` (15 minutes). Either signs in once, as
`ProviderIdentity(provider="email", subject=<address>, email_verified=True)`.

Why a database row, not a stateless signed token: a link or code must work once, also with several replicas,
so something shared has to remember that it was used. The row is that record, and then the token itself need
not carry anything: it is 32 random bytes, stored as its SHA-256; the code is stored as an HMAC (with
`TEMPA_TOKEN_SECRET`) of the row id and the code, so the table alone cannot be brute-forced. Redeeming locks
the row (`SELECT ... FOR UPDATE`) and sets `used_at` in the same transaction: a second replica waits for the
lock and then sees it used.

- **Bound to the browser that asked:** the row's id is in that browser's signed sign-in cookie. The link only
  signs in there; opened elsewhere (another device, or a mail scanner following links) it says to use the code
  in the first browser, and stays valid. So a link can never sign in someone who did not ask for it (a device
  page opened by somebody else, a forwarded mail).
- **Wrong codes:** 5 per request, then the request is locked (link included); at most `WRONG_CODES_PER_DAY`
  per address across all its requests, counted in the database (so across replicas) by the address's HMAC.
- **No enumeration:** a row is stored for every well-formed request, also for an address that reaches no
  tenant (then without the address in clear, and with a code nobody received), so the answer, the code form
  and the lockout behave the same either way.

Rows are deleted a day after they expire (on the next request).
"""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from tempa_api.auth.identity import ProviderIdentity
from tempa_api.config import Settings
from tempa_api.db.models import EmailLogin
from tempa_api.db.rls import system_context
from tempa_api.services.memberships import MembershipError, normalise_email

PROVIDER = "email"
TTL_SECONDS = 15 * 60
MAX_ATTEMPTS = 5
"""Wrong codes per request before it locks."""
WRONG_CODES_PER_DAY = 20
"""Wrong codes per address in 24 hours, across its requests and all replicas."""
KEEP_AFTER_EXPIRY = timedelta(days=1)


def now() -> datetime:
    return datetime.now(UTC)


def normalise(address: str) -> str | None:
    """The address as Tempa keeps it (trimmed, lower-cased), or None when it is not an e-mail address."""
    try:
        return normalise_email(address)
    except MembershipError:
        return None


def identity(address: str) -> ProviderIdentity:
    """The login an e-mail sign-in vouches for: the mailbox, verified by possession of the link or code."""
    return ProviderIdentity(provider=PROVIDER, subject=address, email=address, email_verified=True)


def _secret(settings: Settings) -> bytes:
    if not settings.token_secret:
        raise RuntimeError("TEMPA_TOKEN_SECRET is not configured")
    return settings.token_secret.encode()


def address_hash(settings: Settings, address: str) -> str:
    return hmac.new(_secret(settings), f"email:{address}".encode(), hashlib.sha256).hexdigest()


def _code_hash(settings: Settings, request_id: uuid.UUID, code: str) -> str:
    return hmac.new(_secret(settings), f"code:{request_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Issued:
    id: uuid.UUID
    token: str
    code: str
    expires_at: datetime


def issue(session: Session, settings: Settings, address: str, *, deliver: bool) -> Issued:
    """Store a new sign-in request for `address` and return its link token and code (to mail when `deliver`;
    otherwise nobody ever sees them). Commits."""
    request_id = uuid.uuid4()
    token = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(1_000_000):06d}"
    expires_at = now() + timedelta(seconds=TTL_SECONDS)
    with system_context(session, "e-mail sign-in: one-time links and codes"):
        session.execute(delete(EmailLogin).where(EmailLogin.expires_at < now() - KEEP_AFTER_EXPIRY))
        session.add(
            EmailLogin(
                id=request_id,
                email_hash=address_hash(settings, address),
                email=address if deliver else None,
                token_hash=_token_hash(token),
                code_hash=_code_hash(settings, request_id, code),
                expires_at=expires_at,
            )
        )
        session.commit()
    return Issued(request_id, token, code, expires_at)


class Refused(Exception):
    """The link or code does not sign in; the message is safe to show."""


class OtherBrowser(Refused):
    """A valid link opened outside the browser that asked for it: it stays valid."""


class WrongCode(Refused):
    pass


EXPIRED = "This sign-in link or code has expired or was already used. Ask for a new one."
LOCKED = "Too many wrong codes. Ask for a new sign-in link."
OTHER_BROWSER = (
    "This link only works in the browser where you asked for it (for the latest link asked for there). Open "
    "it there, or enter the 6-digit code from the mail on that page."
)


def _usable(row: EmailLogin | None) -> EmailLogin:
    if row is None or row.used_at is not None or row.expires_at <= now():
        raise Refused(EXPIRED)
    if row.attempts >= MAX_ATTEMPTS:
        raise Refused(LOCKED)
    return row


def redeem_link(session: Session, token: str, request_id: str | None) -> str:
    """The address a link signs in, once; `request_id` is the one in this browser's sign-in cookie. Commits
    (or rolls back, releasing the row lock, when it refuses)."""
    try:
        with system_context(session, "e-mail sign-in: one-time links and codes"):
            row = _usable(
                session.scalar(
                    select(EmailLogin).where(EmailLogin.token_hash == _token_hash(token)).with_for_update()
                )
            )
            if request_id is None or str(row.id) != request_id or row.email is None:
                raise OtherBrowser(OTHER_BROWSER)  # not spent: it still works in the right browser
            row.used_at = now()
            address = row.email
            session.commit()
    except Refused:
        session.rollback()
        raise
    return address


def redeem_code(session: Session, settings: Settings, request_id: str, code: str) -> str:
    """The address a code signs in, once. A wrong code counts against the request (5) and the address (20 a
    day). Commits (or rolls back when it refuses without counting)."""
    try:
        key = uuid.UUID(request_id)
    except ValueError:
        raise Refused(EXPIRED) from None
    try:
        with system_context(session, "e-mail sign-in: one-time links and codes"):
            row = _usable(session.get(EmailLogin, key, with_for_update=True))
            wrong_today = session.scalar(
                select(func.coalesce(func.sum(EmailLogin.attempts), 0)).where(
                    EmailLogin.email_hash == row.email_hash,
                    # The database's clock, like created_at.
                    EmailLogin.created_at > func.now() - timedelta(days=1),
                )
            )
            if int(wrong_today or 0) >= WRONG_CODES_PER_DAY:
                raise Refused(
                    "Too many wrong codes for this address today. Use the link in the mail, in this browser."
                )
            candidate = code.strip().replace(" ", "").replace("-", "")
            if row.email is None or not hmac.compare_digest(
                _code_hash(settings, row.id, candidate), row.code_hash
            ):
                row.attempts += 1
                left = MAX_ATTEMPTS - row.attempts
                session.commit()
                if left <= 0:
                    raise WrongCode(LOCKED)
                raise WrongCode(f"That code is not right. {left} {'try' if left == 1 else 'tries'} left.")
            row.used_at = now()
            address = row.email
            session.commit()
    except Refused:
        session.rollback()  # a wrong code was committed already
        raise
    return address
