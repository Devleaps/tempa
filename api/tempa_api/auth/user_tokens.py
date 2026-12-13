"""Tempa's own sign-in tokens for Google, GitHub and e-mail logins (TEMPA-062, TEMPA-063).

Entra issues the tokens tempa-web calls tempa-api with; Google and GitHub tokens are not for tempa-api (and an
e-mail sign-in has none), so for those logins tempa-api is the session authority and issues its own, signed
like device tokens (HS256 with `TEMPA_TOKEN_SECRET`, issuer = the public URL) and told apart by `typ` and
audience:

- **user access token**: `typ: user`, audience `tempa`, `TEMPA_USER_TOKEN_TTL_SECONDS` (1 h) and never past
  the sign-in's end. Claims `sub` (user), `tid` (tenant), `acc` (account), `idp` (provider), `ids` (identity
  subject), `email`, `sxp` (end of the sign-in), `mfa` (the provider proved MFA) and `sat` (start of the
  sign-in), both TEMPA-067.
- **refresh token**: `typ: user_refresh`, audience `tempa-refresh`, until the sign-in ends (the tenant's
  login policy `session_hours`, else `TEMPA_USER_SESSION_HOURS`, 12 h). The same claims; renews access tokens.
- **login code**: `typ: login_code`, audience `tempa-web`, 60 s, works once. Handed to tempa-web in the
  redirect; redeemed with the PKCE verifier only tempa-web's server holds.
- **sign-in state**: `typ: signin_state`, audience `tempa-signin`, 10 min (20 for an e-mail sign-in, whose
  link lives 15). The pending login in an httpOnly cookie: state, nonce, PKCE verifier, the flow.
- **device binding**: `typ: device_bind`, audience `tempa-device`, as long as the device code. Set by the
  device page when a code is entered there (TEMPA-211): only that browser may sign in for the code and
  confirm the device.
- **add a login**: `typ: account_link`, audience `tempa-link`, 10 min. Made for a signed-in person by
  `POST /v1/me/logins/start` (TEMPA-212): the account, user and tenant a new login is added to.

A device token (`typ: device`) is never accepted as any of these, nor the other way round.
"""

import base64
import dataclasses
import hashlib
import hmac
import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt

from tempa_api.config import Settings

USER_TYPE = "user"
REFRESH_TYPE = "user_refresh"
CODE_TYPE = "login_code"
STATE_TYPE = "signin_state"
BIND_TYPE = "device_bind"
LINK_TYPE = "account_link"
AUDIENCES = {
    USER_TYPE: "tempa",
    REFRESH_TYPE: "tempa-refresh",
    CODE_TYPE: "tempa-web",
    STATE_TYPE: "tempa-signin",
    BIND_TYPE: "tempa-device",
    LINK_TYPE: "tempa-link",
}
LINK_TTL_SECONDS = 600
LOGIN_CODE_TTL_SECONDS = 60
STATE_TTL_SECONDS = 600


class InvalidUserToken(Exception):
    pass


@dataclass(frozen=True)
class UserTokenClaims:
    user_id: uuid.UUID
    tenant_id: str
    account_id: uuid.UUID
    provider: str
    identity: str
    """The identity's subject at the provider (with `provider`, the login: `services.accounts.member_in`)."""
    email: str
    expires_at: int
    session_expires_at: int
    """When the sign-in ends: no access token outlives it, and the refresh token stops there."""
    mfa: bool = False
    """The login provider proved multi-factor authentication (`mfa` claim, TEMPA-067)."""
    signed_in_at: int | None = None
    """When the sign-in began (`sat`, TEMPA-067): a shorter `session_hours` of the tenant's login policy ends
    it earlier at the next refresh. None for a token from before TEMPA-067."""
    session_id: str | None = None
    """The server-side session (`sid`, TEMPA-229, `services/user_sessions.py`): signing out revokes it. None
    for a token from before TEMPA-229, which then gets one at its next refresh."""
    token_id: str | None = None
    """The token's own id (`jti`): for a refresh token, the one the session must still hold (rotation)."""

    def capped(self, session_seconds: int) -> "UserTokenClaims":
        """The same sign-in, ending no later than `session_seconds` after it began (TEMPA-067)."""
        if self.signed_in_at is None:
            return self
        end = min(self.session_expires_at, self.signed_in_at + session_seconds)
        return dataclasses.replace(self, session_expires_at=end)


def _secret(settings: Settings) -> str:
    if not settings.token_secret:
        raise InvalidUserToken("TEMPA_TOKEN_SECRET is not configured")
    return settings.token_secret


def issuer(settings: Settings) -> str:
    return settings.public_url.rstrip("/")


def _encode(settings: Settings, typ: str, claims: dict[str, Any], ttl: int) -> str:
    now = int(time.time())
    body = {"iss": issuer(settings), "aud": AUDIENCES[typ], "typ": typ, "iat": now, "exp": now + ttl} | claims
    return jwt.encode(body, _secret(settings), algorithm="HS256")


def _decode(settings: Settings, typ: str, token: str, require: list[str]) -> dict[str, Any]:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            _secret(settings),
            algorithms=["HS256"],
            audience=AUDIENCES[typ],
            issuer=issuer(settings),
            options={"require": ["exp", "typ", *require]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidUserToken(str(exc)) from exc
    if claims.get("typ") != typ:
        raise InvalidUserToken(f"not a {typ} token")
    return claims


def is_user_token(settings: Settings, token: str) -> bool:
    """Whether a bearer token claims to be a Tempa user access token (unverified: `verify_user_token`
    checks it)."""
    try:
        claims: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return False
    return bool(claims.get("iss") == issuer(settings) and claims.get("typ") == USER_TYPE)


def _login_claims(claims: UserTokenClaims) -> dict[str, Any]:
    body: dict[str, Any] = {
        "sub": str(claims.user_id),
        "tid": claims.tenant_id,
        "acc": str(claims.account_id),
        "idp": claims.provider,
        "ids": claims.identity,
        "email": claims.email,
        "sxp": claims.session_expires_at,
        "mfa": claims.mfa,
    }
    if claims.signed_in_at is not None:
        body["sat"] = claims.signed_in_at
    if claims.session_id is not None:
        body["sid"] = claims.session_id
    return body


_LOGIN_CLAIMS = ["sub", "tid", "acc", "idp", "ids", "email", "sxp"]


def _claims(raw: dict[str, Any]) -> UserTokenClaims:
    try:
        return UserTokenClaims(
            user_id=uuid.UUID(str(raw["sub"])),
            tenant_id=str(raw["tid"]),
            account_id=uuid.UUID(str(raw["acc"])),
            provider=str(raw["idp"]),
            identity=str(raw["ids"]),
            email=str(raw["email"]),
            expires_at=int(raw["exp"]),
            session_expires_at=int(raw["sxp"]),
            mfa=raw.get("mfa") is True,
            signed_in_at=int(raw["sat"]) if raw.get("sat") is not None else None,
            session_id=str(raw["sid"]) if raw.get("sid") is not None else None,
            token_id=str(raw["jti"]) if raw.get("jti") is not None else None,
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise InvalidUserToken("malformed claims") from exc


def issue_user_tokens(
    settings: Settings, claims: UserTokenClaims, *, refresh_id: str | None = None
) -> dict[str, Any]:
    """A fresh access token for the sign-in `claims` describes (never past its end), and its refresh token
    (with `refresh_id` as its `jti`: the one the session holds, TEMPA-229)."""
    now = int(time.time())
    remaining = claims.session_expires_at - now
    if remaining <= 0:
        raise InvalidUserToken("the sign-in has ended")
    body = _login_claims(claims)
    ttl = min(settings.user_token_ttl_seconds, remaining)
    refresh = body | ({"jti": refresh_id} if refresh_id is not None else {})
    return {
        "access_token": _encode(settings, USER_TYPE, body, ttl),
        "token_type": "Bearer",
        "expires_in": ttl,
        "refresh_token": _encode(settings, REFRESH_TYPE, refresh, remaining),
    }


def verify_user_token(settings: Settings, token: str) -> UserTokenClaims:
    return _claims(_decode(settings, USER_TYPE, token, _LOGIN_CLAIMS))


def verify_refresh_token(settings: Settings, token: str) -> UserTokenClaims:
    return _claims(_decode(settings, REFRESH_TYPE, token, _LOGIN_CLAIMS))


def new_sign_in(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    tenant_id: str,
    account_id: uuid.UUID,
    provider: str,
    identity: str,
    email: str,
    mfa: bool = False,
    session_seconds: int | None = None,
) -> UserTokenClaims:
    """The claims of a sign-in that starts now and lasts `session_seconds`: the tenant's login policy
    (TEMPA-067), else `TEMPA_USER_SESSION_HOURS`."""
    now = int(time.time())
    lasts = session_seconds if session_seconds is not None else settings.user_session_hours * 3600
    return UserTokenClaims(
        user_id=user_id,
        tenant_id=tenant_id,
        account_id=account_id,
        provider=provider,
        identity=identity,
        email=email,
        expires_at=now,
        session_expires_at=now + lasts,
        mfa=mfa,
        signed_in_at=now,
    )


# --- the login code handed to tempa-web -----------------------------------------------------------------


def pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


Spend = Callable[[str, int], bool]
"""Records a login code's `jti` (until its expiry) as redeemed; False when it was redeemed before. Postgres
since TEMPA-229 (`services/user_sessions.spend_code`): a code works once on every replica."""


def issue_login_code(
    settings: Settings, claims: UserTokenClaims, *, code_challenge: str, accepted: list[dict[str, Any]]
) -> str:
    """The short-lived code tempa-web redeems for tokens, bound to tempa-web's PKCE challenge."""
    body = _login_claims(claims)
    body |= {"jti": secrets.token_urlsafe(16), "chal": code_challenge, "inv": accepted}
    return _encode(settings, CODE_TYPE, body, LOGIN_CODE_TTL_SECONDS)


def redeem_login_code(
    settings: Settings, code: str, code_verifier: str, spend: Spend
) -> tuple[UserTokenClaims, list[dict[str, Any]]]:
    """The sign-in behind a login code and the invites it accepted; the verifier must match the code's
    challenge, and the code works once (`spend`). The claims carry no session: the caller starts one."""
    raw = _decode(settings, CODE_TYPE, code, [*_LOGIN_CLAIMS, "jti", "chal"])
    if not code_verifier or not hmac.compare_digest(pkce_challenge(code_verifier), str(raw["chal"])):
        raise InvalidUserToken("the code verifier does not match")
    if not spend(str(raw["jti"]), int(raw["exp"])):
        raise InvalidUserToken("this code was already used")
    accepted = raw.get("inv")
    claims = dataclasses.replace(_claims(raw), session_id=None, token_id=None)
    return claims, accepted if isinstance(accepted, list) else []


# --- the pending sign-in, in an httpOnly cookie ------------------------------------------------------------


def encode_state(settings: Settings, pending: dict[str, Any], ttl: int = STATE_TTL_SECONDS) -> str:
    """The pending sign-in, signed; 10 minutes, or as long as an e-mail link is valid (TEMPA-063)."""
    return _encode(settings, STATE_TYPE, {"p": pending}, ttl)


def decode_state(settings: Settings, value: str) -> dict[str, Any]:
    pending = _decode(settings, STATE_TYPE, value, ["p"])["p"]
    if not isinstance(pending, dict):
        raise InvalidUserToken("malformed sign-in state")
    return pending


def encode_device_binding(settings: Settings, authorization_id: str, ttl: int) -> str:
    """The device authorization this browser entered the code for on the device page (TEMPA-211), signed."""
    return _encode(settings, BIND_TYPE, {"d": authorization_id}, max(ttl, 1))


def decode_device_binding(settings: Settings, value: str) -> str:
    """The device authorization id of a binding cookie; InvalidUserToken when forged or expired."""
    return str(_decode(settings, BIND_TYPE, value, ["d"])["d"])


@dataclass(frozen=True)
class LinkRequest:
    """Who adds a login (TEMPA-212): the signed-in person's account, user and the tenant they work in."""

    account_id: str
    user_id: str
    tenant_id: str


def encode_link_request(settings: Settings, request: LinkRequest) -> str:
    return _encode(
        settings,
        LINK_TYPE,
        {"acc": request.account_id, "sub": request.user_id, "tid": request.tenant_id},
        LINK_TTL_SECONDS,
    )


def decode_link_request(settings: Settings, value: str) -> LinkRequest:
    """InvalidUserToken when forged or older than 10 minutes."""
    claims = _decode(settings, LINK_TYPE, value, ["acc", "sub", "tid"])
    return LinkRequest(str(claims["acc"]), str(claims["sub"]), str(claims["tid"]))
