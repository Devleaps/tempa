"""MCP OAuth (TEMPA-092): tempa-api as the authorisation server of /mcp.

The test plays the MCP client (registration, authorization request with PKCE, token endpoint) and the browser
(the sign-in through a fake Google, GitHub, Microsoft or the e-mail sign-in, the tenant choice and the consent
page). The providers are the fakes of tests/test_google_github_login.py and tests/test_device_auth.py.
"""

import base64
import dataclasses
import hashlib
import json
import re
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from tempa_api import csp
from tempa_api.auth import email_login
from tempa_api.auth.entra import EntraClaims
from tempa_api.auth.providers import get_login_providers
from tempa_api.auth.tokens import issue_access_token as issue_device_token
from tempa_api.config import Settings
from tempa_api.db.models import (
    AuditLog,
    ConfigVersion,
    Device,
    McpClient,
    McpGrant,
    McpRefreshToken,
    Tenant,
    User,
)
from tempa_api.db.rls import bind_tenant
from tempa_api.mail import get_mail_transport
from tempa_api.routes.device import get_code_exchanger
from tests.auth_helpers import auth, entra_token
from tests.test_device_auth import FakeEntra
from tests.test_email_login import Recorder, configure, mailed
from tests.test_google_github_login import (
    SECRET,
    FakeProvider,
    acme,
    github_login,
    google_login,
    member,
)
from tests.test_login_policy import set_policy
from tests.test_mcp_server import HEADERS

__all__ = ["acme"]  # a fixture

BASE = "https://tempa.test"
RESOURCE = f"{BASE}/mcp"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
LOOPBACK = "http://localhost:33418/callback"
OPERATOR_EMAIL = "ops@example.com"


@dataclass
class MfaEntra(FakeEntra):
    """Entra whose ID token says (`amr`) whether the person used a second factor (TEMPA-067)."""

    mfa: bool = False

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> EntraClaims:
        claims = super().exchange(
            code=code, redirect_uri=redirect_uri, code_verifier=code_verifier, nonce=nonce
        )
        return dataclasses.replace(claims, auth_methods=frozenset({"pwd", "mfa"} if self.mfa else {"pwd"}))


@dataclass
class Fakes:
    google: FakeProvider
    github: FakeProvider
    entra: MfaEntra


@pytest.fixture
def fakes(app: FastAPI, settings: Settings) -> Fakes:
    settings.token_secret = SECRET
    found = Fakes(
        FakeProvider("google", "Google", google_login()), FakeProvider("github", "GitHub"), MfaEntra()
    )
    app.dependency_overrides[get_login_providers] = lambda: {"google": found.google, "github": found.github}
    app.dependency_overrides[get_code_exchanger] = lambda: found.entra
    return found


@pytest.fixture
def https(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=BASE, follow_redirects=False) as c:
        yield c


@pytest.fixture
def ann(fakes: Fakes, acme: None, owner_engine: Engine) -> None:
    """Ann (Google) belongs to acme only."""
    member(owner_engine, google_login(), "acme")


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


@dataclass
class McpClientApp:
    """What an MCP client holds: its registration and one authorization's PKCE verifier and state."""

    client_id: str
    redirect_uri: str
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    state: str = field(default_factory=lambda: secrets.token_urlsafe(12))

    @property
    def challenge(self) -> str:
        return s256(self.verifier)


def register(client: TestClient, **metadata: Any) -> Any:
    body = {"client_name": "Claude", "redirect_uris": [CLAUDE]} | metadata
    return client.post("/v1/oauth/register", json=body)


def new_client(client: TestClient, redirect_uri: str = CLAUDE, **metadata: Any) -> McpClientApp:
    response = register(client, redirect_uris=[redirect_uri], **metadata)
    assert response.status_code == 201, response.text
    return McpClientApp(response.json()["client_id"], redirect_uri)


def authorize(client: TestClient, app: McpClientApp, **params: Any) -> Any:
    query = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": app.redirect_uri,
        "code_challenge": app.challenge,
        "code_challenge_method": "S256",
        "state": app.state,
        "resource": RESOURCE,
    } | params
    return client.get("/v1/oauth/authorize", params={k: v for k, v in query.items() if v is not None})


def signed_request(page: str) -> str:
    found = re.search(r'name="mcp" value="([^"]+)"', page)
    assert found, page
    return found.group(1)


def sign_in(client: TestClient, app: McpClientApp, provider: str = "google", **params: Any) -> Any:
    """From the authorization request to the page after the provider: the consent page, a tenant choice or a
    refusal."""
    page = authorize(client, app, **params)
    assert page.status_code == 200, page.text
    start = client.get(f"/v1/auth/{provider}/start", params={"mcp": signed_request(page.text)})
    assert start.status_code == 303, start.text
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return client.get(f"/v1/auth/{provider}/callback", params={"state": state, "code": "the-code"})


def back_at_client(response: Any, app: McpClientApp) -> dict[str, str]:
    assert response.status_code == 303, response.text
    location = urlparse(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == app.redirect_uri
    query = {k: v[0] for k, v in parse_qs(location.query).items()}
    assert query["state"] == app.state and query["iss"] == BASE
    return query


SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
"""What a browser sends with the consent form posted from Tempa's own page (TEMPA-230)."""


def allow(client: TestClient, app: McpClientApp) -> str:
    response = client.post("/v1/auth/mcp/consent", data={"decision": "allow"}, headers=SAME_ORIGIN)
    return back_at_client(response, app)["code"]


def exchange(client: TestClient, app: McpClientApp, code: str, **form: str | None) -> Any:
    """Redeem a code; a form field given as None is left out."""
    data: dict[str, str | None] = {
        "grant_type": "authorization_code",
        "client_id": app.client_id,
        "code": code,
        "redirect_uri": app.redirect_uri,
        "code_verifier": app.verifier,
        "resource": RESOURCE,
    }
    data.update(form)
    return client.post("/v1/oauth/token", data={k: v for k, v in data.items() if v is not None})


def connect(client: TestClient, app: McpClientApp | None = None, provider: str = "google") -> dict[str, Any]:
    """The whole connection: register, sign in, allow, redeem. The token response."""
    app = app or new_client(client)
    consent = sign_in(client, app, provider)
    assert consent.status_code == 200 and "Allow access to Tempa" in consent.text, consent.text
    response = exchange(client, app, allow(client, app))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json() | {"client": app}
    return body


def refresh(client: TestClient, app: McpClientApp, token: str, **form: str) -> Any:
    data = {"grant_type": "refresh_token", "client_id": app.client_id, "refresh_token": token} | form
    return client.post("/v1/oauth/token", data=data)


MCP_HOST = {"Host": "testserver"}
"""The MCP transport's DNS rebinding protection allows the test server's host name (`mcp_server.mcp_app`)."""


def mcp(client: TestClient, token: str, method: str = "tools/list", **extra: str) -> Any:
    headers = HEADERS | MCP_HOST | auth(token) | extra
    return client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}, headers=headers
    )


def tool(client: TestClient, token: str, name: str) -> Any:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}},
        headers=HEADERS | MCP_HOST | auth(token),
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    assert not result.get("isError"), text
    return result.get("structuredContent", {}).get("result", json.loads(text) if text else None)


def audit_actions(db: Session, tenant: str) -> list[str]:
    db.expire_all()
    return list(db.scalars(select(AuditLog.action).where(AuditLog.tenant_id == tenant).order_by(AuditLog.id)))


# --- metadata and the challenge -----------------------------------------------------------------------------


def test_protected_resource_metadata(https: TestClient) -> None:
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        body = https.get(path).json()
        assert body["resource"] == RESOURCE
        assert body["authorization_servers"] == [BASE]
        assert body["scopes_supported"] == ["mcp", "offline_access"]
        assert body["bearer_methods_supported"] == ["header"]


def test_authorization_server_metadata(https: TestClient) -> None:
    body = https.get("/.well-known/oauth-authorization-server").json()
    assert body["issuer"] == BASE
    assert body["authorization_endpoint"] == f"{BASE}/v1/oauth/authorize"
    assert body["token_endpoint"] == f"{BASE}/v1/oauth/token"
    assert body["registration_endpoint"] == f"{BASE}/v1/oauth/register"
    assert body["revocation_endpoint"] == f"{BASE}/v1/oauth/revoke"
    assert body["code_challenge_methods_supported"] == ["S256"]
    assert body["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert body["response_types_supported"] == ["code"]
    assert body["token_endpoint_auth_methods_supported"] == ["none"]
    assert body["authorization_response_iss_parameter_supported"] is True


def test_mcp_without_a_token_answers_the_challenge(https: TestClient, settings: Settings) -> None:
    settings.token_secret = SECRET
    response = https.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=HEADERS)
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in challenge
    assert "error=" not in challenge  # no credentials, no error code (RFC 6750 §3.1)


@pytest.mark.parametrize("token", ["not-a-jwt", "a.b.c"])
def test_mcp_with_a_bad_token_answers_invalid_token(
    https: TestClient, settings: Settings, token: str
) -> None:
    settings.token_secret = SECRET
    response = mcp(https, token)
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]
    assert "resource_metadata=" in response.headers["www-authenticate"]


def test_an_expired_or_forged_mcp_token_is_refused(https: TestClient, ann: None, settings: Settings) -> None:
    tokens = connect(https)
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    expired = jwt.encode(claims | {"exp": 1}, SECRET, algorithm="HS256")
    forged = jwt.encode(claims, "another-secret-0123456789-0123456789", algorithm="HS256")
    elsewhere = jwt.encode(claims | {"aud": "https://other.example/mcp"}, SECRET, algorithm="HS256")
    for token in (expired, forged, elsewhere):
        response = mcp(https, token)
        assert response.status_code == 401 and 'error="invalid_token"' in response.headers["www-authenticate"]


# --- dynamic client registration ----------------------------------------------------------------------------


def test_a_public_client_registers(https: TestClient, settings: Settings, db: Session) -> None:
    settings.token_secret = SECRET
    response = register(https, redirect_uris=[CLAUDE, LOOPBACK], software_id="claude-code")
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["client_id"].startswith("tmc_")
    assert "client_secret" not in body
    assert body["token_endpoint_auth_method"] == "none"
    assert body["redirect_uris"] == [CLAUDE, LOOPBACK]
    assert body["grant_types"] == ["authorization_code", "refresh_token"]
    assert body["scope"] == "mcp offline_access"
    [row] = db.scalars(select(AuditLog).where(AuditLog.action == "mcp.client_register")).all()
    assert row.tenant_id == "devleaps" and row.target == body["client_id"] and row.channel == "mcp"
    assert row.details["client_name"] == "Claude"


@pytest.mark.parametrize(
    "uri",
    [
        "http://localhost:1234/cb",
        "http://127.0.0.1:5555/callback",
        "http://[::1]:8080/cb",
        "https://vscode.dev/redirect",
    ],
)
def test_https_and_loopback_redirect_uris_are_accepted(
    https: TestClient, settings: Settings, uri: str
) -> None:
    settings.token_secret = SECRET
    assert register(https, redirect_uris=[uri]).status_code == 201


@pytest.mark.parametrize(
    ("metadata", "error"),
    [
        ({"redirect_uris": []}, "invalid_redirect_uri"),
        ({"redirect_uris": ["http://evil.example/cb"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["cursor://anysphere/cb"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["https://claude.ai/cb#frag"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["https://user:pw@claude.ai/cb"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["javascript:alert(1)"]}, "invalid_redirect_uri"),
        ({"redirect_uris": [f"https://x.example/{i}" for i in range(11)]}, "invalid_redirect_uri"),
        ({"token_endpoint_auth_method": "client_secret_basic"}, "invalid_client_metadata"),
        ({"grant_types": ["implicit"]}, "invalid_client_metadata"),
        ({"grant_types": ["refresh_token"]}, "invalid_client_metadata"),
        ({"response_types": ["token"]}, "invalid_client_metadata"),
        ({"scope": "mcp admin"}, "invalid_client_metadata"),
    ],
)
def test_unsafe_registrations_are_refused(
    https: TestClient, settings: Settings, db: Session, metadata: dict[str, Any], error: str
) -> None:
    settings.token_secret = SECRET
    response = register(https, **metadata)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == error
    assert db.scalar(select(func.count()).select_from(McpClient)) == 0


def test_registration_is_rate_limited_per_address(https: TestClient, settings: Settings) -> None:
    settings.token_secret = SECRET
    settings.limit_oauth_register_ip_per_minute = 2
    assert [register(https).status_code for _ in range(3)] == [201, 201, 429]


def test_registrations_are_capped_and_unused_ones_pruned(
    https: TestClient, settings: Settings, db: Session
) -> None:
    settings.token_secret = SECRET
    settings.mcp_max_clients = 1
    assert register(https).status_code == 201
    full = register(https)
    assert full.status_code == 503 and full.json()["error"] == "temporarily_unavailable"
    # A day later the unused registration makes room.
    db.execute(update(McpClient).values(created_at=datetime.now(UTC) - timedelta(days=2)))
    db.commit()
    assert register(https).status_code == 201
    assert db.scalar(select(func.count()).select_from(McpClient)) == 1


# --- the authorization request ------------------------------------------------------------------------------


def test_an_unknown_client_or_redirect_is_never_redirected(https: TestClient, fakes: Fakes) -> None:
    app = new_client(https)
    unknown = authorize(https, McpClientApp("tmc_nope", CLAUDE))
    assert unknown.status_code == 400 and "not registered" in unknown.text
    other = authorize(https, app, redirect_uri="https://evil.example/cb")
    assert other.status_code == 400 and "did not register" in other.text
    prefix = authorize(https, app, redirect_uri=CLAUDE + "/more")
    assert prefix.status_code == 400


def test_a_loopback_redirect_may_use_another_port(https: TestClient, fakes: Fakes) -> None:
    app = new_client(https, LOOPBACK)
    assert authorize(https, app, redirect_uri="http://localhost:50123/callback").status_code == 200
    assert authorize(https, app, redirect_uri="http://localhost:50123/other").status_code == 400
    assert authorize(https, app, redirect_uri="http://127.0.0.1:33418/callback").status_code == 400


@pytest.mark.parametrize(
    ("params", "error"),
    [
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge_method": None}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"scope": "mcp admin"}, "invalid_scope"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
    ],
)
def test_bad_requests_go_back_to_the_client_with_an_error(
    https: TestClient, fakes: Fakes, params: dict[str, Any], error: str
) -> None:
    app = new_client(https)
    query = back_at_client(authorize(https, app, **params), app)
    assert query["error"] == error and "code" not in query


def test_the_login_page_offers_every_configured_login(https: TestClient, fakes: Fakes) -> None:
    page = authorize(https, new_client(https))
    assert page.status_code == 200
    assert "<strong>Claude</strong> wants to connect to Tempa" in page.text
    for label in ("Sign in with Microsoft", "Sign in with Google", "Sign in with GitHub"):
        assert label in page.text
    assert page.headers["x-frame-options"] == "DENY"
    # The strict page policy (TEMPA-175), not a narrower one of its own: no script, frames refused.
    policy = page.headers["content-security-policy-report-only"]
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
    assert page.headers["content-security-policy"] == csp.BASELINE


def test_the_consent_lets_its_form_return_to_the_client_only(
    https: TestClient, ann: None, settings: Settings
) -> None:
    """`form-action` also governs the redirect after Allow or Deny: the client's redirect URI's origin is
    added on the consent page, and on no other page (TEMPA-175)."""
    settings.csp_mode = "enforce"
    app = new_client(https, LOOPBACK)
    consent = sign_in(https, app)
    form_action = next(
        part for part in consent.headers["content-security-policy"].split(";") if "form-action" in part
    )
    assert "http://localhost:33418" in form_action.split()
    assert "default-src 'none'" in consent.headers["content-security-policy"]
    page = authorize(https, new_client(https, LOOPBACK))
    assert "http://localhost:33418" not in page.headers["content-security-policy"]


def test_a_tampered_request_does_not_start_a_sign_in(https: TestClient, fakes: Fakes) -> None:
    signed = signed_request(authorize(https, new_client(https)).text)
    head, body, sig = signed.split(".")
    response = https.get("/v1/auth/google/start", params={"mcp": f"{head}.{body}x.{sig}"})
    assert response.status_code == 400 and "expired" in response.text


# --- the whole flow -----------------------------------------------------------------------------------------


def test_connect_with_google_and_use_the_mcp_server(https: TestClient, ann: None, db: Session) -> None:
    app = new_client(https)
    consent = sign_in(https, app)
    assert consent.status_code == 200
    for text in ("<strong>Claude</strong>", "ann@acme-corp.com", "<strong>Acme</strong>", "claude.ai"):
        assert text in consent.text
    assert "use the Tempa MCP tools" in consent.text and "at most 30 days" in consent.text
    assert consent.headers["x-frame-options"] == "DENY"
    tokens = exchange(https, app, allow(https, app)).json()
    assert tokens["token_type"] == "Bearer" and tokens["scope"] == "mcp offline_access"
    assert tokens["expires_in"] == 3600 and tokens["refresh_token"].startswith("tmrt_")
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    assert claims["typ"] == "mcp" and claims["aud"] == RESOURCE and claims["iss"] == BASE
    assert claims["tid"] == "acme" and claims["cid"] == app.client_id
    # The token works on /mcp, in its tenant.
    assert mcp(https, tokens["access_token"]).status_code == 200
    assert tool(https, tokens["access_token"], "list_tenants")["current"] == "acme"
    # Audited in the tenant, with the client and the scopes; the code is not.
    db.expire_all()
    [row] = db.scalars(select(AuditLog).where(AuditLog.action == "mcp.authorize")).all()
    assert (row.tenant_id, row.actor, row.target, row.channel) == (
        "acme",
        "ann@acme-corp.com",
        app.client_id,
        "mcp",
    )
    assert row.details["scope"] == "mcp offline_access" and row.details["redirect_host"] == "claude.ai"


def test_connect_with_github(https: TestClient, fakes: Fakes, acme: None, owner_engine: Engine) -> None:
    fakes.github.identity = github_login()
    member(owner_engine, github_login(), "acme")
    tokens = connect(https, provider="github")
    assert jwt.decode(tokens["access_token"], options={"verify_signature": False})["tid"] == "acme"


def test_connect_with_microsoft(
    https: TestClient, fakes: Fakes, published: ConfigVersion, db: Session
) -> None:
    """An Entra sign-in from the installation's directory: its tenant, with the roles of its groups."""
    fakes.entra.email, fakes.entra.groups = "dev@example.com", frozenset({"grp-platform-owners"})
    app = new_client(https)
    page = authorize(https, app)
    start = https.get("/v1/auth/entra/start", params={"mcp": signed_request(page.text)})
    assert start.status_code == 303 and start.headers["location"].startswith(
        "https://login.example/authorize"
    )
    assert fakes.entra.seen[-1]["redirect_uri"] == f"{BASE}/v1/auth/entra/callback"
    state = fakes.entra.seen[-1]["state"]
    consent = https.get("/v1/auth/entra/callback", params={"state": state, "code": "the-code"})
    assert consent.status_code == 200 and "dev@example.com" in consent.text, consent.text
    tokens = exchange(https, app, allow(https, app)).json()
    assert tool(https, tokens["access_token"], "list_tenants")["current"] == "devleaps"
    nodes = tool(https, tokens["access_token"], "list_nodes")
    assert nodes["nodes"], "the Entra groups' roles apply"
    assert https.get("/v1/auth/entra/start").status_code == 404  # only for an MCP connection


def test_connect_with_an_email_link(
    https: TestClient, app: FastAPI, settings: Settings, fakes: Fakes, acme: None, owner_engine: Engine
) -> None:
    configure(settings)
    outbox = Recorder()
    app.dependency_overrides[get_mail_transport] = lambda: outbox
    address = "eve@acme.example"
    member(owner_engine, email_login.identity(address), "acme")
    client_app = new_client(https)
    page = authorize(https, client_app)
    assert "E-mail me a sign-in link" in page.text
    asked = https.post(
        "/v1/auth/email/start", params={"mcp": signed_request(page.text)}, data={"email": address}
    )
    assert asked.status_code == 200, asked.text
    mail = mailed(outbox, address)
    assert "connect an application to Tempa" in outbox.sent[0].body
    consent = https.post("/v1/auth/email/code", data={"code": mail.code})
    assert consent.status_code == 200 and "Allow access to Tempa" in consent.text, consent.text
    tokens = exchange(https, client_app, allow(https, client_app)).json()
    assert tool(https, tokens["access_token"], "list_tenants")["current"] == "acme"


def test_without_offline_access_there_is_no_refresh_token(https: TestClient, ann: None) -> None:
    app = new_client(https)
    sign_in(https, app, scope="mcp")
    tokens = exchange(https, app, allow(https, app)).json()
    assert tokens["scope"] == "mcp" and "refresh_token" not in tokens
    assert mcp(https, tokens["access_token"]).status_code == 200


def test_denying_goes_back_with_access_denied(https: TestClient, ann: None, db: Session) -> None:
    app = new_client(https)
    sign_in(https, app)
    denied = https.post("/v1/auth/mcp/consent", data={"decision": "deny"}, headers=SAME_ORIGIN)
    query = back_at_client(denied, app)
    assert query["error"] == "access_denied" and "code" not in query
    assert db.scalar(select(func.count()).select_from(McpGrant)) == 0


def test_the_consent_needs_the_browser_that_signed_in(https: TestClient, ann: None) -> None:
    client_app = new_client(https)
    sign_in(https, client_app)
    cross = https.post(
        "/v1/auth/mcp/consent", data={"decision": "allow"}, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert cross.status_code == 403
    https.cookies.clear()  # another browser
    response = https.post("/v1/auth/mcp/consent", data={"decision": "allow"}, headers=SAME_ORIGIN)
    assert response.status_code == 400 and "location" not in response.headers


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Site": "same-site", "Origin": BASE},
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {},
    ],
)
def test_the_consent_is_answered_only_on_tempas_own_page(
    https: TestClient, ann: None, db: Session, headers: dict[str, str]
) -> None:
    """TEMPA-230: only a post from Tempa's own consent page (same-origin) grants anything; another host under
    the same site (`same-site`) is refused like another site."""
    sign_in(https, new_client(https))
    refused = https.post("/v1/auth/mcp/consent", data={"decision": "allow"}, headers=headers)
    assert refused.status_code == 403 and "location" not in refused.headers
    assert grants(db) == []


def test_a_browser_without_fetch_metadata_answers_with_tempas_origin(https: TestClient, ann: None) -> None:
    app = new_client(https)
    sign_in(https, app)
    response = https.post("/v1/auth/mcp/consent", data={"decision": "allow"}, headers={"Origin": BASE})
    assert back_at_client(response, app)["code"]


def test_nobody_without_a_tenant_gets_a_code(
    https: TestClient, fakes: Fakes, acme: None, db: Session
) -> None:
    app = new_client(https)
    refused = sign_in(https, app)
    assert refused.status_code == 403 and "not part of a Tempa organisation" in refused.text
    back = re.search(r'href="([^"]+)">Back to the application', refused.text)
    assert back and "error=access_denied" in back.group(1).replace("&amp;", "&")
    assert db.scalar(select(func.count()).select_from(McpGrant)) == 0


# --- the token endpoint -------------------------------------------------------------------------------------


@pytest.fixture
def code(https: TestClient, ann: None) -> tuple[McpClientApp, str]:
    app = new_client(https)
    sign_in(https, app)
    return app, allow(https, app)


def test_the_wrong_verifier_is_refused(https: TestClient, code: tuple[McpClientApp, str]) -> None:
    app, value = code
    response = exchange(https, app, value, code_verifier=secrets.token_urlsafe(48))
    assert response.status_code == 400 and response.json()["error"] == "invalid_grant"
    assert exchange(https, app, value, code_verifier=None).json()["error"] == "invalid_grant"
    assert exchange(https, app, value).status_code == 200  # the right one still works once


def test_the_wrong_redirect_uri_is_refused(https: TestClient, code: tuple[McpClientApp, str]) -> None:
    app, value = code
    assert (
        exchange(https, app, value, redirect_uri="https://claude.ai/other").json()["error"] == "invalid_grant"
    )
    assert exchange(https, app, value, redirect_uri=None).json()["error"] == "invalid_grant"


def test_the_wrong_resource_is_refused(https: TestClient, code: tuple[McpClientApp, str]) -> None:
    app, value = code
    response = exchange(https, app, value, resource="https://other.example/mcp")
    assert response.status_code == 400 and response.json()["error"] == "invalid_target"


def test_another_client_cannot_redeem_the_code(https: TestClient, code: tuple[McpClientApp, str]) -> None:
    app, value = code
    thief = new_client(https)
    thief.verifier = app.verifier
    assert exchange(https, thief, value).json()["error"] == "invalid_grant"
    unknown = McpClientApp("tmc_unknown", CLAUDE, verifier=app.verifier)
    assert exchange(https, unknown, value).status_code == 401


def test_a_code_works_once_and_its_replay_revokes_the_grant(
    https: TestClient, code: tuple[McpClientApp, str], db: Session
) -> None:
    app, value = code
    tokens = exchange(https, app, value).json()
    replay = exchange(https, app, value)
    assert replay.status_code == 400 and replay.json()["error"] == "invalid_grant"
    assert mcp(https, tokens["access_token"]).status_code == 401
    assert refresh(https, app, tokens["refresh_token"]).json()["error"] == "invalid_grant"
    assert "mcp.token_revoke" in audit_actions(db, "acme")


def test_an_expired_code_is_refused(https: TestClient, code: tuple[McpClientApp, str], db: Session) -> None:
    app, value = code
    db.execute(update(McpGrant).values(code_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert exchange(https, app, value).json()["error"] == "invalid_grant"


def test_unsupported_grants(https: TestClient, code: tuple[McpClientApp, str]) -> None:
    app, _ = code
    response = https.post("/v1/oauth/token", data={"grant_type": "password", "client_id": app.client_id})
    assert response.json()["error"] == "unsupported_grant_type"


def test_refresh_rotates_and_a_reused_token_revokes_the_connection(
    https: TestClient, ann: None, db: Session
) -> None:
    first = connect(https)
    app: McpClientApp = first["client"]
    second = refresh(https, app, first["refresh_token"])
    assert second.status_code == 200, second.text
    renewed = second.json()
    assert renewed["refresh_token"] != first["refresh_token"]
    assert mcp(https, renewed["access_token"]).status_code == 200
    # The spent token comes back: someone has a copy. The whole connection ends.
    reused = refresh(https, app, first["refresh_token"])
    assert reused.status_code == 400 and reused.json()["error"] == "invalid_grant"
    assert refresh(https, app, renewed["refresh_token"]).json()["error"] == "invalid_grant"
    assert mcp(https, renewed["access_token"]).status_code == 401
    db.expire_all()
    [grant] = db.scalars(select(McpGrant)).all()
    assert grant.status == "revoked" and grant.revoked_reason == "refresh token reused"
    assert db.scalar(select(func.count()).select_from(McpRefreshToken)) == 0
    [row] = db.scalars(select(AuditLog).where(AuditLog.action == "mcp.token_revoke")).all()
    assert row.tenant_id == "acme" and row.details["reason"] == "refresh token reused"


def test_refresh_tokens_are_stored_hashed(https: TestClient, ann: None, db: Session) -> None:
    tokens = connect(https)
    hashes = set(db.scalars(select(McpRefreshToken.token_hash)))
    assert tokens["refresh_token"] not in hashes
    assert hashlib.sha256(tokens["refresh_token"].encode()).hexdigest() in hashes


def test_refresh_needs_its_own_client_and_cannot_add_scopes(https: TestClient, ann: None) -> None:
    tokens = connect(https)
    app: McpClientApp = tokens["client"]
    other = new_client(https)
    assert refresh(https, other, tokens["refresh_token"]).json()["error"] == "invalid_grant"
    narrowed = refresh(https, app, tokens["refresh_token"], scope="mcp")
    assert narrowed.status_code == 200 and narrowed.json()["scope"] == "mcp"
    wider = refresh(https, app, narrowed.json()["refresh_token"], scope="mcp admin")
    assert wider.json()["error"] == "invalid_scope"


def test_the_connection_ends_with_its_grant(https: TestClient, ann: None, db: Session) -> None:
    tokens = connect(https)
    db.execute(update(McpGrant).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert refresh(https, tokens["client"], tokens["refresh_token"]).json()["error"] == "invalid_grant"
    assert mcp(https, tokens["access_token"]).status_code == 401


# --- revocation (RFC 7009) ----------------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["refresh_token", "access_token"])
def test_the_client_revokes_its_connection(https: TestClient, ann: None, db: Session, which: str) -> None:
    tokens = connect(https)
    app: McpClientApp = tokens["client"]
    response = https.post("/v1/oauth/revoke", data={"token": tokens[which], "client_id": app.client_id})
    assert response.status_code == 200
    assert mcp(https, tokens["access_token"]).status_code == 401
    assert refresh(https, app, tokens["refresh_token"]).json()["error"] == "invalid_grant"
    db.expire_all()
    [row] = db.scalars(select(AuditLog).where(AuditLog.action == "mcp.token_revoke")).all()
    assert row.details["reason"] == "revoked by the client" and row.actor == f"client:{app.client_id}"


def test_revoking_an_unknown_or_anothers_token_changes_nothing(https: TestClient, ann: None) -> None:
    tokens = connect(https)
    other = new_client(https)
    for token, client_id in [("tmrt_nothing", other.client_id), (tokens["refresh_token"], other.client_id)]:
        assert (
            https.post("/v1/oauth/revoke", data={"token": token, "client_id": client_id}).status_code == 200
        )
    assert mcp(https, tokens["access_token"]).status_code == 200


# --- tenants, row-level security, suspension ----------------------------------------------------------------


def test_someone_in_two_tenants_chooses_and_the_token_stays_there(
    https: TestClient, ann: None, owner_engine: Engine
) -> None:
    member(owner_engine, google_login(), "devleaps")
    app = new_client(https)
    choice = sign_in(https, app)
    assert choice.status_code == 200 and "Choose an organisation" in choice.text
    consent = https.post("/v1/auth/choose", data={"tenant": "acme"})
    assert consent.status_code == 200 and "<strong>Acme</strong>" in consent.text
    tokens = exchange(https, app, allow(https, app)).json()
    assert tool(https, tokens["access_token"], "list_tenants")["current"] == "acme"
    # Bound to that tenant: switching inside an MCP session is TEMPA-093.
    switched = mcp(https, tokens["access_token"], **{"X-Tempa-Tenant": "devleaps"})
    assert switched.status_code == 403 and "signed in to tenant acme" in switched.json()["detail"]
    # Row-level security: the grant and its refresh token are acme's rows only.
    for tenant, expected in (("devleaps", 0), ("acme", 1)):
        with Session(owner_engine) as session:
            bind_tenant(session, tenant)
            assert session.scalar(select(func.count()).select_from(McpGrant)) == expected
            assert session.scalar(select(func.count()).select_from(McpRefreshToken)) == expected
    with Session(owner_engine) as session:  # no tenant: nothing, not even the registered clients
        assert session.scalar(select(func.count()).select_from(McpGrant)) == 0
        assert session.scalar(select(func.count()).select_from(McpClient)) == 0


def test_a_suspended_tenant_is_refused(https: TestClient, ann: None, db: Session) -> None:
    tokens = connect(https)
    db.execute(update(Tenant).where(Tenant.id == "acme").values(status="suspended"))
    db.commit()
    blocked = mcp(https, tokens["access_token"])
    assert blocked.status_code == 403 and "suspended" in blocked.text
    assert refresh(https, tokens["client"], tokens["refresh_token"]).json()["error"] == "invalid_grant"
    refused = sign_in(https, new_client(https))
    assert refused.status_code == 403 and "suspended" in refused.text
    # Reactivated: the connection works again (nothing was revoked).
    db.execute(update(Tenant).where(Tenant.id == "acme").values(status="active"))
    db.commit()
    assert mcp(https, tokens["access_token"]).status_code == 200


def test_a_removed_user_loses_access(https: TestClient, ann: None, db: Session) -> None:
    tokens = connect(https)
    db.query(McpRefreshToken).delete()
    db.query(McpGrant).delete()
    db.query(User).filter(User.tenant_id == "acme").delete()
    db.commit()
    assert mcp(https, tokens["access_token"]).status_code == 401


# --- only on /mcp; the other tokens still work there --------------------------------------------------------


def test_the_mcp_token_is_refused_everywhere_else(https: TestClient, ann: None) -> None:
    token = connect(https)["access_token"]
    for path in ("/v1/me", "/v1/me/tenants", "/v1/nodes", "/v1/mcp/auth"):
        response = https.get(path, headers=auth(token))
        assert response.status_code == 401, path
        assert "Tempa MCP server (/mcp) only" in response.json()["detail"]
    spoofed = https.get("/v1/me", headers=auth(token) | {"X-Tempa-Channel": "mcp"})
    assert spoofed.status_code == 401


def test_pasted_entra_and_device_tokens_still_work_on_mcp(
    https: TestClient, published: ConfigVersion, settings: Settings, db: Session
) -> None:
    settings.token_secret = SECRET
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    assert mcp(https, owner).status_code == 200
    user_id = uuid.UUID(https.get("/v1/me", headers=auth(owner)).json()["user_id"])
    device = Device(user_id=user_id, name="laptop")
    db.add(device)
    db.commit()
    token = issue_device_token(settings, user_id=user_id, device_id=device.id, tenant_id="devleaps")
    assert mcp(https, token).status_code == 200
    assert tool(https, token, "list_tenants")["current"] == "devleaps"


# --- the operators' list ------------------------------------------------------------------------------------


def test_operators_see_the_registered_clients(https: TestClient, ann: None, settings: Settings) -> None:
    settings.operators = [OPERATOR_EMAIL]
    connect(https)
    new_client(https, LOOPBACK, client_name="Claude Code")
    operator = auth(entra_token(OPERATOR_EMAIL, []))
    body = https.get("/v1/operator/mcp-clients", headers=operator).json()
    clients = {c["client_name"]: c for c in body["clients"]}
    assert clients["Claude"]["active_connections"] == 1 and clients["Claude"]["last_used_at"]
    assert clients["Claude Code"]["active_connections"] == 0
    assert clients["Claude Code"]["redirect_uris"] == [LOOPBACK]
    owner = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
    assert https.get("/v1/operator/mcp-clients", headers=owner).status_code == 403


# --- the tenant's login policy (TEMPA-067) ------------------------------------------------------------------


def entra_sign_in(client: TestClient, fakes: Fakes, app: McpClientApp) -> Any:
    """The Microsoft sign-in of an MCP connection; the page after it."""
    page = authorize(client, app)
    start = client.get("/v1/auth/entra/start", params={"mcp": signed_request(page.text)})
    assert start.status_code == 303, start.text
    state = fakes.entra.seen[-1]["state"]
    return client.get("/v1/auth/entra/callback", params={"state": state, "code": "the-code"})


def grants(db: Session) -> list[McpGrant]:
    db.expire_all()
    return list(db.scalars(select(McpGrant)))


def test_a_login_the_policy_does_not_allow_gets_no_connection(
    https: TestClient, ann: None, db: Session
) -> None:
    set_policy(db, "acme", {"allowed_providers": ["entra", "github"]})
    refused = sign_in(https, new_client(https))
    assert refused.status_code == 403 and "does not allow signing in with Google" in refused.text
    assert "error=access_denied" in refused.text.replace("&amp;", "&")
    assert grants(db) == []


def test_the_policy_is_checked_again_when_allow_is_pressed(https: TestClient, ann: None, db: Session) -> None:
    app = new_client(https)
    assert sign_in(https, app).status_code == 200  # the consent page
    set_policy(db, "acme", {"allowed_providers": ["entra"]})
    refused = https.post("/v1/auth/mcp/consent", data={"decision": "allow"}, headers=SAME_ORIGIN)
    assert refused.status_code == 403 and "does not allow signing in with Google" in refused.text
    assert grants(db) == []


def test_microsoft_needs_proven_mfa_where_the_policy_requires_it(
    https: TestClient, fakes: Fakes, published: ConfigVersion, db: Session
) -> None:
    set_policy(db, "devleaps", {"require_mfa": True})
    refused = entra_sign_in(https, fakes, new_client(https))
    assert refused.status_code == 403 and "requires multi-factor authentication" in refused.text
    assert grants(db) == []
    fakes.entra.mfa = True
    app = new_client(https)
    consent = entra_sign_in(https, fakes, app)
    assert consent.status_code == 200 and "Allow access to Tempa" in consent.text, consent.text
    tokens = exchange(https, app, allow(https, app)).json()
    assert mcp(https, tokens["access_token"]).status_code == 200
    [grant] = grants(db)
    assert (grant.provider, grant.login_mfa) == ("entra", True)


def test_a_policy_change_stops_running_connections(https: TestClient, ann: None, db: Session) -> None:
    tokens = connect(https)
    set_policy(db, "acme", {"allowed_providers": ["entra", "github"]})
    blocked = mcp(https, tokens["access_token"])
    assert blocked.status_code == 403 and "does not allow signing in with Google" in blocked.text
    refused = refresh(https, tokens["client"], tokens["refresh_token"])
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_grant"
    # Nothing was revoked: allowed again, the connection works again.
    set_policy(db, "acme", None)
    assert mcp(https, tokens["access_token"]).status_code == 200
    assert refresh(https, tokens["client"], tokens["refresh_token"]).status_code == 200


def test_a_connection_without_proven_mfa_stops_when_the_policy_requires_it(
    https: TestClient, ann: None, db: Session
) -> None:
    tokens = connect(https)  # Google without `amr`
    set_policy(db, "acme", {"require_mfa": True})
    assert mcp(https, tokens["access_token"]).status_code == 403
    assert refresh(https, tokens["client"], tokens["refresh_token"]).json()["error"] == "invalid_grant"


def test_the_policys_session_hours_end_a_connection(https: TestClient, ann: None, db: Session) -> None:
    tokens = connect(https)
    db.execute(update(McpGrant).values(created_at=datetime.now(UTC) - timedelta(hours=3)))
    db.commit()
    # Without a stored policy a connection lasts TEMPA_MCP_SESSION_DAYS.
    renewed = refresh(https, tokens["client"], tokens["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    # With one, its session_hours count from the consent, like a web sign-in's.
    set_policy(db, "acme", {"session_hours": 2})
    over = refresh(https, tokens["client"], renewed.json()["refresh_token"])
    assert over.json()["error"] == "invalid_grant" and "every 2 hours" in over.json()["error_description"]
    assert mcp(https, renewed.json()["access_token"]).status_code == 401


def test_no_token_outlives_the_policys_session(https: TestClient, ann: None, db: Session) -> None:
    set_policy(db, "acme", {"session_hours": 1})
    tokens = connect(https)
    [grant] = grants(db)
    [stored] = db.scalars(select(McpRefreshToken)).all()
    assert stored.expires_at <= grant.created_at + timedelta(hours=1, seconds=5)
    assert tokens["expires_in"] <= 3600
    later = datetime.now(UTC) - timedelta(minutes=50)
    db.execute(update(McpGrant).values(created_at=later))
    db.commit()
    renewed = refresh(https, tokens["client"], tokens["refresh_token"]).json()
    assert renewed["expires_in"] <= 10 * 60 + 5  # the access token ends with the session
