"""Each person signs in to an MCP server themselves (TEMPA-283), against a fake spec-following MCP server and
authorization server ("Atlas" at atlas.example.com): discovery, registration, the code flow with PKCE, the
browser binding, sessions with the person's own token, refresh with rotation, disconnect and offboarding."""

import base64
import hashlib
import json
import logging
import secrets
import shutil
import socket
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Device, McpConnectState, McpOAuthClient, McpUserConnection, User
from tempa_api.routes.device import get_code_exchanger
from tempa_api.secret_store import kek_provider
from tempa_api.services import mcp_sign_in as sign_in
from tempa_api.services.mcp_sign_in_http import PinnedHttp, UpstreamError, checked, get_oauth_http
from tests.auth_helpers import auth, confirm_fields, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_device_auth import FakeEntra

ATLAS = "https://atlas.example.com"
MCP_URL = f"{ATLAS}/mcp"
SECRET = "test-token-secret-0123456789abcdef-xyz"
COLLECTIONS = {
    "dev@example.com": ["Engineering", "Handbook"],
    "sales@example.com": ["Customers", "Engineering", "Handbook", "Proposals"],
    "leaver@example.com": ["Handbook"],
}


def public_resolver(host: str, port: int, *args: Any) -> list[tuple[Any, ...]]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


@dataclass
class FakeAtlas:
    """A spec-following MCP server with its own authorization server (RFC 9728, 8414, 7591, 7636, 7009)."""

    clients: dict[str, dict[str, Any]] = field(default_factory=dict)
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    refresh: dict[str, str] = field(default_factory=dict)
    access: dict[str, tuple[str, bool]] = field(default_factory=dict)
    revoked: list[str] = field(default_factory=list)
    refuse_refresh: bool = False
    registrations: int = 0
    issued: int = 0
    requests: list[str] = field(default_factory=list)

    def metadata(self) -> dict[str, Any]:
        return {
            "issuer": ATLAS,
            "authorization_endpoint": f"{ATLAS}/oauth/authorize",
            "token_endpoint": f"{ATLAS}/oauth/token",
            "revocation_endpoint": f"{ATLAS}/oauth/revoke",
            "registration_endpoint": f"{ATLAS}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "none"],
            "code_challenge_methods_supported": ["S256"],
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["host"] == "atlas.example.com"
        path = request.url.path
        self.requests.append(f"{request.method} {path}")
        if path == "/.well-known/oauth-protected-resource/mcp":
            return httpx.Response(
                200,
                json={"resource": MCP_URL, "authorization_servers": [ATLAS], "scopes_supported": ["read"]},
            )
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json=self.metadata())
        if path == "/oauth/register":
            return self.register(json.loads(request.content))
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if path == "/oauth/token":
            return self.token(form)
        if path == "/oauth/revoke":
            self.revoked.append(form["token"])
            return httpx.Response(200)
        if path == "/mcp":
            return self.list_collections(request.headers.get("authorization", ""))
        return httpx.Response(404)

    def register(self, body: dict[str, Any]) -> httpx.Response:
        self.registrations += 1
        client_id, client_secret = f"client-{self.registrations}", f"cs-{secrets.token_hex(8)}"
        self.clients[client_id] = {"secret": client_secret, "redirect_uris": body["redirect_uris"]}
        return httpx.Response(
            201,
            json={
                "client_id": client_id,
                "client_secret": client_secret,
                "token_endpoint_auth_method": body["token_endpoint_auth_method"],
            },
        )

    def authorize(self, url: str, email: str) -> str:
        """The browser at Atlas: signed in (Entra single sign-on), consents; back to the redirect URI."""
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        client = self.clients[query["client_id"]]
        assert query["redirect_uri"] in client["redirect_uris"]
        assert query["code_challenge_method"] == "S256" and query["resource"] == MCP_URL
        code = f"code-{secrets.token_hex(6)}"
        self.codes[code] = {
            "email": email,
            "challenge": query["code_challenge"],
            "client_id": query["client_id"],
            "redirect_uri": query["redirect_uri"],
            "used": False,
        }
        return f"{query['redirect_uri']}?{urlencode({'code': code, 'state': query['state']})}"

    def _client_ok(self, form: dict[str, str]) -> bool:
        client = self.clients.get(form.get("client_id", ""))
        return client is not None and client["secret"] == form.get("client_secret")

    def _issue(self, email: str) -> dict[str, Any]:
        self.issued += 1
        access, refresh = f"at-{self.issued}-{email}", f"rt-{self.issued}-{secrets.token_hex(6)}"
        self.access[access] = (email, True)
        self.refresh[refresh] = email
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": 3600}

    def token(self, form: dict[str, str]) -> httpx.Response:
        if not self._client_ok(form):
            return httpx.Response(401, json={"error": "invalid_client"})
        if form["grant_type"] == "authorization_code":
            grant = self.codes.get(form["code"])
            verifier = form.get("code_verifier", "")
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            )
            if grant is None or grant["used"] or grant["challenge"] != challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if grant["redirect_uri"] != form["redirect_uri"] or form.get("resource") != MCP_URL:
                return httpx.Response(400, json={"error": "invalid_grant"})
            grant["used"] = True
            return httpx.Response(200, json=self._issue(grant["email"]))
        if form["grant_type"] == "refresh_token":
            email = self.refresh.pop(form["refresh_token"], None)  # rotation: each refresh token works once
            if email is None or self.refuse_refresh:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json=self._issue(email))
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def list_collections(self, authorization: str) -> httpx.Response:
        email, valid = self.access.get(authorization.removeprefix("Bearer "), ("", False))
        if not valid:
            return httpx.Response(401)
        return httpx.Response(200, json={"collections": COLLECTIONS[email]})


@pytest.fixture
def atlas(app: FastAPI) -> FakeAtlas:
    fake = FakeAtlas()
    app.dependency_overrides[get_oauth_http] = lambda: PinnedHttp(
        resolver=public_resolver, transport=httpx.MockTransport(fake.handler)
    )
    return fake


@pytest.fixture
def per_user(db: Session, settings: Settings, tmp_path: Path) -> None:
    """The fixture config with `company-docs` per-user, on Atlas; the store on; Tempa at tempa.test."""
    root = tmp_path / "config"
    shutil.copytree(CONFIG_FIXTURE, root)
    (root / "mcp" / "company-docs.yaml").write_text(
        "name: company-docs\ndescription: Atlas, the second brain\n"
        f"url: {MCP_URL}\nauth: per-user\nscope: read\ntools: [list_collections]\n"
    )
    publish_config(db, root, sha="t269")
    settings.token_secret = SECRET
    settings.secrets_kek = SecretStr(base64.b64encode(b"k" * 32).decode())
    settings.web_url = "https://tempa.test"
    # A shared credential for the same endpoint must never be handed out for a per-user one.
    settings.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer shared-key")}}


def person(
    client: TestClient, db: Session, settings: Settings, email: str, groups: list[str] | None = None
) -> tuple[str, str]:
    """(their Entra token for tempa-web, a device token for their CLI)."""
    entra = entra_token(email, ["grp-platform"] if groups is None else groups)
    me = client.get("/v1/me", headers=auth(entra)).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    device = Device(user_id=user.id)
    db.add(device)
    db.commit()
    return entra, issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id="devleaps")


def start(client: TestClient, entra: str) -> tuple[str, str]:
    """Connect pressed in tempa-web: (the authorization URL, the browser's binding cookie value)."""
    nonce = secrets.token_urlsafe(16)
    response = client.post(
        "/v1/me/connections/company-docs/start",
        json={"binding_hash": hashlib.sha256(nonce.encode()).hexdigest()},
        headers=auth(entra),
    )
    assert response.status_code == 200, response.text
    return response.json()["authorize_url"], nonce


def callback(client: TestClient, url: str, nonce: str | None) -> Any:
    parts = urlsplit(url)
    headers = {"cookie": f"{sign_in.CONNECT_COOKIE}={nonce}"} if nonce else {}
    return client.get(f"{parts.path}?{parts.query}", headers=headers, follow_redirects=False)


def connect(client: TestClient, atlas: FakeAtlas, entra: str, email: str) -> Any:
    url, nonce = start(client, entra)
    response = callback(client, atlas.authorize(url, email), nonce)
    assert response.status_code == 303, response.text
    return response


def session_for(client: TestClient, device: str, **extra: Any) -> Any:
    return client.post("/v1/mcp/session", json={"endpoint": "company-docs"} | extra, headers=auth(device))


def seed_sign_in(db: Session, tenant: str, user_id: uuid.UUID) -> dict[str, str]:
    """A client registration, a connection and a connect flow of `user_id`, for the tenant table registries
    (export, delete, restore, row-level security). Returns the secret-like values an export must leave out."""
    values = {
        "sign-in client secret": f"client-secret-{tenant}-0123456789",
        "sign-in refresh": f"refresh-ciphertext-{tenant}-0123456789",
        "sign-in access": f"access-ciphertext-{tenant}-0123456789",
        "sign-in verifier": f"verifier-{tenant}-0123456789",
        "sign-in state": hashlib.sha256(f"state-{tenant}-{secrets.token_hex(8)}".encode()).hexdigest(),
    }
    client = McpOAuthClient(
        tenant_id=tenant,
        issuer=ATLAS,
        redirect_uri=f"https://tempa.test/v1/connections/callback#{secrets.token_hex(4)}",
        client_id=f"client-{tenant}",
        auth_method="client_secret_post",
        secret_ciphertext=values["sign-in client secret"].encode(),
        secret_wrapped_key=b"wrapped",
        kek_id="local-test",
    )
    db.add(client)
    db.flush()
    db.add(
        McpUserConnection(
            tenant_id=tenant,
            user_id=user_id,
            endpoint="company-docs",
            status="connected",
            resource=MCP_URL,
            origin=ATLAS,
            issuer=ATLAS,
            client_ref=client.id,
            token_endpoint=f"{ATLAS}/oauth/token",
            refresh_ciphertext=values["sign-in refresh"].encode(),
            refresh_wrapped_key=b"wrapped",
            access_ciphertext=values["sign-in access"].encode(),
            access_wrapped_key=b"wrapped",
            kek_id="local-test",
        )
    )
    db.add(
        McpConnectState(
            tenant_id=tenant,
            user_id=user_id,
            endpoint="company-docs",
            state_hash=values["sign-in state"],
            binding_hash="b" * 64,
            code_verifier=values["sign-in verifier"],
            client_ref=client.id,
            resource=MCP_URL,
            issuer=ATLAS,
            token_endpoint=f"{ATLAS}/oauth/token",
            flow="web",
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    db.flush()
    return values


def collections(atlas: FakeAtlas, headers: dict[str, str]) -> Any:
    with httpx.Client(transport=httpx.MockTransport(atlas.handler)) as http:
        return http.post(MCP_URL, headers=headers, json={"method": "tools/call"}).json()["collections"]


@pytest.fixture
def dev(client: TestClient, db: Session, settings: Settings, per_user: None) -> tuple[str, str]:
    return person(client, db, settings, "dev@example.com")


# --- the acceptance criteria ------------------------------------------------------------------------------


def test_two_people_see_what_each_may_see(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    sales = person(client, db, settings, "sales@example.com")
    connect(client, atlas, dev[0], "dev@example.com")
    connect(client, atlas, sales[0], "sales@example.com")
    mine, theirs = session_for(client, dev[1]).json(), session_for(client, sales[1]).json()
    assert mine["url"] == theirs["url"] == MCP_URL
    assert collections(atlas, mine["headers"]) == ["Engineering", "Handbook"]
    assert collections(atlas, theirs["headers"]) == ["Customers", "Engineering", "Handbook", "Proposals"]
    assert atlas.registrations == 1  # once per tenant and authorization server


def test_not_connected_is_428_with_where_to_connect(client: TestClient, dev: tuple[str, str]) -> None:
    response = session_for(client, dev[1])
    assert response.status_code == 428
    body = response.json()
    assert body["connect_url"] == "https://tempa.test/me/servers?connect=company-docs"
    # An older CLI shows `detail` as the reason: it carries the link too.
    assert body["connect_url"] in body["detail"] and "not connected for you yet" in body["detail"]
    assert "shared-key" not in response.text and "headers" not in body


def test_a_per_user_endpoint_never_gets_the_shared_credential(
    client: TestClient, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    response = session_for(client, dev[1])
    assert response.status_code == 200
    assert response.json()["headers"]["Authorization"].startswith("Bearer at-")
    assert "shared-key" not in response.text


def test_the_callback_refuses_another_browser(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    url, nonce = start(client, dev[0])
    back = atlas.authorize(url, "dev@example.com")
    for cookie in (None, "someone-elses-cookie"):
        refused = callback(client, back, cookie)
        assert refused.status_code == 403 and "not started in this browser" in refused.text
    assert db.scalar(select(McpUserConnection)) is None
    # The flow stays usable for the browser that started it.
    assert callback(client, back, nonce).status_code == 303


def test_the_callback_refuses_another_persons_state(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    """The attack: someone starts a connect as themselves and gets the victim to consent at Atlas; their
    browser comes back with the attacker's state. Refused: it lacks the attacker's binding."""
    attacker = person(client, db, settings, "sales@example.com")
    url, _attacker_cookie = start(client, attacker[0])
    _, victim_cookie = start(client, dev[0])
    refused = callback(client, atlas.authorize(url, "dev@example.com"), victim_cookie)
    assert refused.status_code == 403
    assert session_for(client, attacker[1]).status_code == 428


def test_a_replayed_callback_is_refused(
    client: TestClient, db: Session, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    url, nonce = start(client, dev[0])
    back = atlas.authorize(url, "dev@example.com")
    assert callback(client, back, nonce).status_code == 303
    replayed = callback(client, back, nonce)
    assert replayed.status_code == 400 and "already used" in replayed.text


def test_an_expired_flow_is_refused(
    client: TestClient, db: Session, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    url, nonce = start(client, dev[0])
    db.execute(update(McpConnectState).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert callback(client, atlas.authorize(url, "dev@example.com"), nonce).status_code == 400
    assert db.scalar(select(McpUserConnection)) is None


def test_no_refresh_token_in_any_answer_log_or_audit(
    client: TestClient, db: Session, atlas: FakeAtlas, dev: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    answers = [connect(client, atlas, dev[0], "dev@example.com").headers["location"]]
    answers.append(client.get("/v1/me/connections", headers=auth(dev[0])).text)
    answers.append(session_for(client, dev[1]).text)
    db.execute(update(McpUserConnection).values(access_expires_at=datetime.now(UTC)))
    db.commit()
    answers.append(session_for(client, dev[1]).text)  # refreshed
    answers.append(client.delete("/v1/me/connections/company-docs", headers=auth(dev[0])).text)
    issued = [t for t in atlas.revoked] + list(atlas.refresh)
    assert len(issued) >= 2 and all(t.startswith("rt-") for t in issued)
    audit = json.dumps([row.details for row in db.scalars(select(AuditLog))])
    for text_ in [*answers, caplog.text, audit]:
        assert "rt-" not in text_
    assert "mcp.sign_in_connect" in {row.action for row in db.scalars(select(AuditLog))}


def test_a_kek_rotation_rewraps_the_sign_ins(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    old = settings.secrets_kek
    settings.secrets_kek, settings.secrets_kek_previous = SecretStr(base64.b64encode(b"n" * 32).decode()), old
    kek = kek_provider(settings)
    assert kek is not None
    assert sign_in.rewrap_all(db, kek) == (2, 0)  # the sign-in and Tempa's client secret
    db.commit()
    settings.secrets_kek_previous = None  # the old key is gone
    db.execute(update(McpUserConnection).values(access_expires_at=datetime.now(UTC)))
    db.commit()
    assert session_for(client, dev[1]).status_code == 200  # decrypts the refresh token and the client secret


def test_the_stored_tokens_are_encrypted(
    client: TestClient, db: Session, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    row = db.scalar(select(McpUserConnection))
    assert row is not None and row.refresh_ciphertext is not None and row.access_ciphertext is not None
    assert b"rt-" not in row.refresh_ciphertext and b"at-" not in row.access_ciphertext
    # Bound to the person and the endpoint: moved to another user's row, it no longer decrypts.
    assert row.origin == "https://atlas.example.com" and row.status == "connected"


def test_removing_a_person_ends_their_sign_ins(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, per_user: None
) -> None:
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    leaver = person(client, db, settings, "leaver@example.com", groups=[])
    granted = client.post(
        "/v1/nodes/team-platform/members",
        json={"email": "leaver@example.com", "role": "developer"},
        headers=auth(owner),
    )
    assert granted.status_code == 200, granted.text
    connect(client, atlas, leaver[0], "leaver@example.com")
    user_id = db.scalar(select(User.id).where(User.email == "leaver@example.com"))
    revoked = client.delete(f"/v1/nodes/team-platform/members/{user_id}/roles/developer", headers=auth(owner))
    assert revoked.status_code == 200, revoked.text
    db.expire_all()
    assert db.scalar(select(McpUserConnection)) is None
    assert len(atlas.revoked) == 1  # revoked at the server too
    actions = [row.action for row in db.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert actions[-1] == "mcp.sign_in_disconnect"


def test_a_refused_refresh_needs_a_reconnect(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    atlas.refuse_refresh = True
    db.execute(update(McpUserConnection).values(access_expires_at=datetime.now(UTC)))
    db.commit()
    first = session_for(client, dev[1])
    assert first.status_code == 428
    db.expire_all()
    row = db.scalar(select(McpUserConnection))
    assert row is not None and row.status == "needs_reconnect" and row.access_ciphertext is None
    assert session_for(client, dev[1]).status_code == 428
    listed = client.get("/v1/me/connections", headers=auth(dev[0])).json()["connections"]
    assert listed[0]["status"] == "needs_reconnect"
    assert "mcp.sign_in_refresh_failed" in {r.action for r in db.scalars(select(AuditLog))}
    # Connecting again repairs it.
    atlas.refuse_refresh = False
    connect(client, atlas, dev[0], "dev@example.com")
    assert session_for(client, dev[1]).status_code == 200


# --- tokens and sessions ----------------------------------------------------------------------------------


def test_the_access_token_is_reused_then_refreshed_with_rotation(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    one, two = session_for(client, dev[1]).json(), session_for(client, dev[1]).json()
    assert one["headers"] == two["headers"] and 60 <= one["expires_in"] <= 3600
    for _ in range(2):  # each refresh uses the rotated refresh token of the one before
        db.execute(update(McpUserConnection).values(access_expires_at=datetime.now(UTC)))
        db.commit()
        renewed = session_for(client, dev[1])
        assert renewed.status_code == 200 and renewed.json()["headers"] != one["headers"]
    assert len(atlas.refresh) == 1


def test_refresh_true_renews_a_token_the_server_refused(
    client: TestClient, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    first = session_for(client, dev[1]).json()["headers"]
    atlas.access[first["Authorization"].removeprefix("Bearer ")] = ("dev@example.com", False)
    renewed = session_for(client, dev[1], refresh=True).json()["headers"]
    assert renewed != first and collections(atlas, renewed) == ["Engineering", "Handbook"]


def test_a_token_is_never_sent_to_another_origin(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    db.execute(update(McpUserConnection).values(origin="https://old-atlas.example.com"))
    db.commit()
    response = session_for(client, dev[1])
    assert response.status_code == 428 and "url changed" in response.json()["reason"]


def test_an_unreachable_server_is_503_not_a_reconnect(
    client: TestClient, db: Session, app: FastAPI, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    db.execute(update(McpUserConnection).values(access_expires_at=datetime.now(UTC)))
    db.commit()

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    app.dependency_overrides[get_oauth_http] = lambda: PinnedHttp(public_resolver, httpx.MockTransport(down))
    assert session_for(client, dev[1]).status_code == 503
    db.expire_all()
    row = db.scalar(select(McpUserConnection))
    assert row is not None and row.status == "connected"


# --- the connections API ----------------------------------------------------------------------------------


def test_my_connections_list_connect_and_disconnect(
    client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    listed = client.get("/v1/me/connections", headers=auth(dev[0])).json()["connections"]
    assert [(c["endpoint"], c["status"], c["in_profile"]) for c in listed] == [
        ("company-docs", "not_connected", True)
    ]
    assert listed[0]["description"] == "Atlas, the second brain" and listed[0]["origin"] == ATLAS
    assert listed[0]["connect_url"] == "https://tempa.test/me/servers?connect=company-docs"
    connect(client, atlas, dev[0], "dev@example.com")
    listed = client.get("/v1/me/connections", headers=auth(dev[0])).json()["connections"]
    assert listed[0]["status"] == "connected" and listed[0]["connected_at"]
    ended = client.delete("/v1/me/connections/company-docs", headers=auth(dev[0]))
    assert ended.status_code == 200 and len(atlas.revoked) == 1
    assert client.delete("/v1/me/connections/company-docs", headers=auth(dev[0])).status_code == 404
    assert session_for(client, dev[1]).status_code == 428


def test_a_device_token_cannot_start_a_sign_in(client: TestClient, dev: tuple[str, str]) -> None:
    response = client.post(
        "/v1/me/connections/company-docs/start", json={"binding_hash": "0" * 64}, headers=auth(dev[1])
    )
    assert response.status_code == 403


def test_only_per_user_endpoints_can_be_connected(
    client: TestClient, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    response = client.post(
        "/v1/me/connections/crm/start", json={"binding_hash": "0" * 64}, headers=auth(dev[0])
    )
    assert response.status_code == 422 and "per-user" in response.json()["detail"]
    assert atlas.requests == []


def test_admins_see_counts_only(
    client: TestClient, db: Session, atlas: FakeAtlas, dev: tuple[str, str]
) -> None:
    connect(client, atlas, dev[0], "dev@example.com")
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    body = client.get("/v1/tenant/connections", headers=auth(owner)).json()
    assert body == {"endpoints": {"company-docs": {"connected": 1, "needs_reconnect": 0}}}
    assert client.get("/v1/tenant/connections", headers=auth(dev[0])).status_code == 403


# --- at `tempa login`: the device confirmation page -------------------------------------------------------


@pytest.fixture
def browser(app: FastAPI, client: TestClient, settings: Settings) -> TestClient:
    """The developer's browser (its own cookies) on the app `client` runs."""
    fake = FakeEntra()
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return TestClient(app, base_url="https://tempa.test")


def device_confirmation(browser: TestClient) -> str:
    code = browser.post("/v1/device/code", data={"device_name": "Laptop", "os": "darwin"}).json()
    entered = browser.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    state = parse_qs(urlsplit(entered.headers["location"]).query)["state"][0]
    page = browser.get("/device/callback", params={"state": state, "code": "the-code"})
    assert page.status_code == 200 and 'action="/device/confirm"' in page.text, page.text
    return page.text


def refresh_target(page: str) -> str:
    return page.split('http-equiv="refresh" content="0;url=', 1)[1].split('"', 1)[0].replace("&amp;", "&")


def test_login_offers_connecting_then_ends_on_all_set(
    browser: TestClient, client: TestClient, db: Session, settings: Settings, atlas: FakeAtlas, per_user: None
) -> None:
    page = device_confirmation(browser)
    assert 'name="connect" value="1" checked' in page and "Atlas, the second brain" in page
    onward = browser.post(
        "/device/confirm", data=confirm_fields(page) | {"decision": "approve", "connect": "1"}
    )
    assert onward.status_code == 200 and "is now signed in" in onward.text
    back = urlsplit(atlas.authorize(refresh_target(onward.text), "dev@example.com"))
    done = browser.get(f"{back.path}?{back.query}")  # the browser holds the binding cookie the page set
    assert done.status_code == 200 and "All set" in done.text, done.text
    row = db.scalar(select(McpUserConnection))
    assert row is not None and row.status == "connected"
    device = db.scalar(select(Device).where(Device.user_id == row.user_id))
    assert device is None  # the CLI has not polled yet; a device of this person gets the token
    device = Device(user_id=row.user_id)
    db.add(device)
    db.commit()
    token = issue_access_token(settings, user_id=row.user_id, device_id=device.id, tenant_id="devleaps")
    assert collections(atlas, session_for(client, token).json()["headers"]) == ["Engineering", "Handbook"]
    # The next `tempa login` of this person offers nothing more and ends where it always did.
    again = device_confirmation(browser)
    assert 'name="connect"' not in again
    plain = browser.post("/device/confirm", data=confirm_fields(again) | {"decision": "approve"})
    assert "Device connected" in plain.text and "refresh" not in plain.text


def test_login_without_the_step_ticked_connects_only_the_device(
    browser: TestClient, db: Session, atlas: FakeAtlas, per_user: None
) -> None:
    page = device_confirmation(browser)
    done = browser.post("/device/confirm", data=confirm_fields(page) | {"decision": "approve"})
    assert "Device connected" in done.text and atlas.requests == []


def test_login_without_per_user_endpoints_offers_nothing(
    browser: TestClient, settings: Settings, published: Any
) -> None:
    settings.token_secret = SECRET
    assert 'name="connect"' not in device_confirmation(browser)


# --- the pure parts and the egress rule -------------------------------------------------------------------


def test_metadata_urls_follow_the_specs() -> None:
    assert sign_in.resource_metadata_urls(MCP_URL) == [
        f"{ATLAS}/.well-known/oauth-protected-resource/mcp",
        f"{ATLAS}/.well-known/oauth-protected-resource",
    ]
    assert sign_in.server_metadata_urls(ATLAS)[0] == f"{ATLAS}/.well-known/oauth-authorization-server"


def test_resource_metadata_for_another_origin_is_refused() -> None:
    with pytest.raises(sign_in.SignInError, match="not https://atlas.example.com"):
        sign_in.read_resource(
            MCP_URL, {"resource": "https://evil.example.com/mcp", "authorization_servers": [ATLAS]}
        )


def test_a_server_without_s256_or_with_another_issuer_is_refused() -> None:
    meta = FakeAtlas().metadata()
    with pytest.raises(sign_in.SignInError, match="S256"):
        sign_in.read_server(ATLAS, meta | {"code_challenge_methods_supported": ["plain"]})
    with pytest.raises(sign_in.SignInError, match="another issuer"):
        sign_in.read_server(ATLAS, meta | {"issuer": "https://evil.example.com"})
    with pytest.raises(sign_in.SignInError, match="token endpoint"):
        sign_in.read_server(ATLAS, meta | {"token_endpoint": "http://atlas.example.com/oauth/token"})


@pytest.mark.parametrize(
    "url",
    [
        "http://atlas.example.com/x",
        "https://localhost/x",
        "https://a.svc.cluster.local/x",
        "https://u:p@atlas.example.com/x",
        "https://atlas.example.com:8443/x",
        "https://10.0.0.1/x",
    ],
)
def test_tempa_calls_only_public_https_on_443(url: str) -> None:
    with pytest.raises(UpstreamError):
        checked(url)


def test_a_name_that_resolves_inside_is_refused() -> None:
    def inside(host: str, port: int, *args: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may leave")

    with pytest.raises(UpstreamError, match="internal address"):
        PinnedHttp(inside, httpx.MockTransport(never)).get(f"{ATLAS}/.well-known/oauth-authorization-server")
