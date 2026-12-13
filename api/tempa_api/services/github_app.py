"""The GitHub App (TEMPA-080): a tenant installs Tempa's GitHub App on its config repo instead of handing over
a token. Tempa then reads the repo and posts commit statuses with short-lived installation tokens, syncs on a
push and validates every pull request to the config branch.

- **Off until configured**: `TEMPA_GITHUB_APP_ID`, `_SLUG`, `_PRIVATE_KEY` and `_WEBHOOK_SECRET` (from the
  vault, after a person registered the app). Until then every endpoint answers 503 and tempa-web hides it.
- **Binding**: a platform owner starts the install (`state`: HMAC-signed tenant, actor and expiry, against
  CSRF); GitHub sends the browser back with the installation id; the same platform owner binds it with that
  state. Tempa asks GitHub for the installation (it must exist) and refuses one another tenant has bound.
- **Proof of the installation** (TEMPA-228): the app asks the person to authorize it during the install
  (`TEMPA_GITHUB_APP_CLIENT_ID`/`_SECRET`, "Request user authorization (OAuth) during installation"); GitHub
  sends an OAuth code with the installation id, and the installation must be among the person's own
  (`GET /user/installations`). The state is single-use. Without the OAuth client binding answers 503.
- **Credentials**: a `github` source with `credentials: github_app` is read with an installation token of the
  tenant's own installation, never with the installation-wide `TEMPA_GITHUB_TOKEN` (TEMPA-052 review fix).
"""

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import Tenant
from tempa_api.db.rls import system_context
from tempa_api.services.github import StatusState
from tempa_api.services.tenant_settings import GITHUB_APP

STATE_TTL_SECONDS = 15 * 60
SPENT_STATES = "github_app_spent_states"
"""`platform_settings` key: the install states already used to bind, nonce -> expiry (TEMPA-228)."""
MAX_USER_INSTALLATION_PAGES = 10
API_URL = "https://api.github.com"


class AppError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Installation:
    id: int
    account: str
    """The user or organisation the app is installed on."""


class AppClient(Protocol):
    """GitHub's API as the app itself (tests use a fake)."""

    def installation(self, installation_id: int) -> Installation | None: ...

    def installation_token(self, installation_id: int) -> str: ...

    def user_installations(self, code: str) -> frozenset[int]:
        """The installations of this app the person who authorized `code` can see on GitHub (TEMPA-228):
        the OAuth code GitHub sent with the install, exchanged for a user token, then
        `GET /user/installations`. AppError(403) when GitHub does not accept the code."""
        ...


# --- the install state -------------------------------------------------------------------------------------


def _state_key(settings: Settings) -> bytes:
    assert settings.token_secret is not None  # the settings refuse the app without it
    return hmac.new(settings.token_secret.encode(), b"tempa github-app state", hashlib.sha256).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_state(settings: Settings, tenant_id: str, actor: str, now: float | None = None) -> str:
    """`<payload>.<mac>`: who started the install, for which tenant, until when, and a nonce that makes it
    single-use (TEMPA-228)."""
    payload = json.dumps(
        {
            "t": tenant_id,
            "a": actor,
            "exp": int((now or time.time()) + STATE_TTL_SECONDS),
            "n": secrets.token_urlsafe(16),
        },
        separators=(",", ":"),
    ).encode()
    mac = hmac.new(_state_key(settings), payload, hashlib.sha256).digest()
    return f"{_b64(payload)}.{_b64(mac)}"


@dataclass(frozen=True)
class State:
    nonce: str
    expires: int


def read_state(
    settings: Settings, state: str, tenant_id: str, actor: str, now: float | None = None
) -> State | None:
    """The state, when this installation made it for this tenant and person and it has not expired."""
    try:
        payload_text, mac_text = state.split(".", 1)
        payload, mac = _unb64(payload_text), _unb64(mac_text)
        expected = hmac.new(_state_key(settings), payload, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            return None
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None
    ok = (
        isinstance(data, dict)
        and data.get("t") == tenant_id
        and data.get("a") == actor
        and isinstance(data.get("exp"), int)
        and data["exp"] > (now or time.time())
        and isinstance(data.get("n"), str)
    )
    return State(data["n"], data["exp"]) if ok else None


def state_ok(settings: Settings, state: str, tenant_id: str, actor: str, now: float | None = None) -> bool:
    return read_state(settings, state, tenant_id, actor, now) is not None


def spend_state(session: Session, tenant_id: str, state: State, now: float | None = None) -> bool:
    """Mark the state used (TEMPA-228): False when it was used before. The spent nonces live with the tenant
    (`platform_settings`, pruned once expired), its row locked so two binds with one state cannot both pass.
    Not committed."""
    tenant = session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        return False
    platform = dict(tenant.platform_settings or {})
    moment = now or time.time()
    spent = {n: e for n, e in (platform.get(SPENT_STATES) or {}).items() if isinstance(e, int) and e > moment}
    if state.nonce in spent:
        return False
    spent[state.nonce] = state.expires
    tenant.platform_settings = platform | {SPENT_STATES: spent}
    session.flush()
    return True


def install_url(settings: Settings, state: str) -> str:
    return f"https://github.com/apps/{settings.github_app_slug}/installations/new?state={state}"


# --- GitHub's API as the app -------------------------------------------------------------------------------


def app_jwt(settings: Settings, now: float | None = None) -> str:
    """The app's own JWT (RS256, at most 10 minutes), for the /app endpoints."""
    assert settings.github_app_private_key is not None and settings.github_app_id
    issued = int(now or time.time()) - 60
    return jwt.encode(
        {"iat": issued, "exp": issued + 540, "iss": settings.github_app_id},
        settings.github_app_private_key.get_secret_value(),
        algorithm="RS256",
    )


class GitHubApp:
    """GitHub's API with the app's JWT; installation tokens are cached until five minutes before they
    expire."""

    def __init__(self, settings: Settings, api_url: str = API_URL, timeout: float = 20.0) -> None:
        self.settings = settings
        self.client = httpx.Client(base_url=api_url, timeout=timeout)
        self._tokens: dict[int, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {app_jwt(self.settings)}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def installation(self, installation_id: int) -> Installation | None:
        response = self.client.get(f"/app/installations/{installation_id}", headers=self._headers())
        if response.status_code == 404:
            return None
        response.raise_for_status()
        data = response.json()
        return Installation(installation_id, str((data.get("account") or {}).get("login") or ""))

    def installation_token(self, installation_id: int) -> str:
        with self._lock:
            cached = self._tokens.get(installation_id)
            if cached is not None and cached[1] > time.time() + 300:
                return cached[0]
        response = self.client.post(
            f"/app/installations/{installation_id}/access_tokens", headers=self._headers()
        )
        response.raise_for_status()
        data = response.json()
        token = str(data["token"])
        with self._lock:
            self._tokens[installation_id] = (token, time.time() + 3600)
        return token

    def user_installations(self, code: str) -> frozenset[int]:
        assert self.settings.github_app_client_id and self.settings.github_app_client_secret
        exchanged = self.client.post(
            f"{self.settings.github_oauth_url.rstrip('/')}/login/oauth/access_token",
            data={
                "client_id": self.settings.github_app_client_id,
                "client_secret": self.settings.github_app_client_secret.get_secret_value(),
                "code": code,
            },
            headers={"Accept": "application/json"},
        )
        exchanged.raise_for_status()
        token = exchanged.json().get("access_token")
        if not isinstance(token, str) or not token:
            raise AppError(403, "GitHub did not confirm who installed the app: start the install again")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        found: set[int] = set()
        for page in range(1, MAX_USER_INSTALLATION_PAGES + 1):
            response = self.client.get(
                "/user/installations", params={"per_page": 100, "page": page}, headers=headers
            )
            response.raise_for_status()
            batch = response.json().get("installations") or []
            found |= {int(i["id"]) for i in batch if isinstance(i, dict) and isinstance(i.get("id"), int)}
            if len(batch) < 100:
                break
        return frozenset(found)


_clients: dict[int, GitHubApp] = {}


def app_client(settings: Settings) -> AppClient:
    """One client per settings object, so installation tokens are cached across requests."""
    key = id(settings)
    if key not in _clients:
        _clients[key] = GitHubApp(settings)
    return _clients[key]


# --- binding an installation to a tenant -------------------------------------------------------------------


def binding_of(platform: dict[str, Any] | None) -> dict[str, Any] | None:
    value = (platform or {}).get(GITHUB_APP)
    return value if isinstance(value, dict) and isinstance(value.get("installation_id"), int) else None


def tenant_for_installation(session: Session, installation_id: int) -> str | None:
    """The tenant that bound this installation, if any. Reads every tenant's binding: a reviewed system
    context, only to route a webhook or refuse a second binding."""
    with system_context(session, "github app: the tenant of an installation"):
        rows = session.execute(select(Tenant.id, Tenant.platform_settings)).all()
    for tenant_id, platform in rows:
        binding = binding_of(platform)
        if binding is not None and binding["installation_id"] == installation_id:
            return str(tenant_id)
    return None


def bind(session: Session, tenant_id: str, installation: Installation, actor: str) -> dict[str, Any]:
    """Bind the installation to the tenant (the session is bound to it). Audited `github_app.bind`.
    Commits."""
    owner = tenant_for_installation(session, installation.id)
    if owner is not None and owner != tenant_id:
        raise AppError(409, "this installation of the GitHub App belongs to another tenant")
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        raise AppError(404, "no such tenant")
    binding = {"installation_id": installation.id, "account": installation.account}
    tenant.platform_settings = dict(tenant.platform_settings or {}) | {GITHUB_APP: binding}
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.GITHUB_APP_BIND,
        target=str(installation.id),
        details=binding,
    )
    session.commit()
    return binding


def unbind(session: Session, tenant_id: str, actor: str, *, reason: str = "unbound") -> bool:
    """Forget the tenant's installation (a platform owner, or GitHub saying it was removed). Audited
    `github_app.unbind`. Commits. False when there was none."""
    tenant = session.get(Tenant, tenant_id)
    if tenant is None or binding_of(tenant.platform_settings) is None:
        return False
    platform = dict(tenant.platform_settings or {})
    old = platform.pop(GITHUB_APP)
    tenant.platform_settings = platform
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.GITHUB_APP_UNBIND,
        target=str(old.get("installation_id")),
        details={"reason": reason},
    )
    session.commit()
    return True


# --- webhooks ----------------------------------------------------------------------------------------------


def signature_ok(settings: Settings, body: bytes, signature: str | None) -> bool:
    """GitHub's `X-Hub-Signature-256`, compared in constant time."""
    assert settings.github_app_webhook_secret is not None
    secret = settings.github_app_webhook_secret.get_secret_value().encode()
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(expected.encode(), (signature or "").encode())


def check_summary(result: dict[str, Any]) -> tuple[StatusState, str]:
    """A commit status for a pull request's head (state, description of at most 140 characters)."""
    if not result["valid"]:
        errors = result["errors"]
        first = next((i for i in result["issues"] if i.get("level") == "error"), None)
        where = f": {first['file']}: {first['message']}" if first else ""
        return "failure", f"{errors} error{'' if errors == 1 else 's'}{where}"[:140]
    s = result["summary"]
    text = f"valid; {s['changed']} changed, {s['added']} added, {s['removed']} removed vs live"
    return "success", text[:140]
