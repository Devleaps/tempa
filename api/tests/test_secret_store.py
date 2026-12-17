"""The encrypted per-tenant secret store (TEMPA-053): envelope encryption, KEK rotation, the metadata-only API
and its MCP tools, row-level security, MCP proxy credentials, and that no value is ever returned or logged.

Every key and value here is generated for the test; none is real.
"""

import base64
import logging
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session

from tempa_api import audit, main
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Device, Tenant, TenantSecret, User
from tempa_api.db.rls import bind_tenant
from tempa_api.secret_store import (
    InvalidKek,
    LocalKek,
    Sealed,
    Undecryptable,
    aad_for,
    kek_id_of,
    kek_provider,
    rewrap,
    seal,
    unseal,
)
from tempa_api.secret_store import __main__ as cli
from tempa_api.services import tenant_secrets as ts
from tests import test_mcp_server as mcp
from tests.auth_helpers import (
    ACME_ENTRA_TENANT,
    ENTRA_TENANT,
    PROD_HOST,
    DirectoriesVerifier,
    auth,
    entra_token,
)
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_tenant_isolation import SIDES, acme_config

DEVLEAPS_OWNER = SIDES["devleaps"].owner
ACME_OWNER = SIDES["acme"].owner
LEAD = auth(entra_token("lead@example.com", ["grp-platform-leads"]))
NL_ADMIN = auth(entra_token("nl@example.com", ["grp-nl-admins"]))
TOKEN = "ghp_" + "t3stT0kenValue" * 3
"""A made-up Git token: it must never appear in a response, a log line, the audit log or the database."""
WEBHOOK = "whsec-" + "x9" * 12


def new_key() -> bytes:
    return os.urandom(32)


def b64(key: bytes) -> SecretStr:
    return SecretStr(base64.b64encode(key).decode())


# --- envelope encryption (pure) ----------------------------------------------------------------------------


def test_round_trip_and_every_value_gets_its_own_data_key() -> None:
    kek = LocalKek(new_key())
    aad = aad_for("acme", "git_token")
    one, two = seal(kek, b"value", aad), seal(kek, b"value", aad)
    assert unseal(kek, one, aad) == unseal(kek, two, aad) == b"value"
    assert one.ciphertext != two.ciphertext and one.wrapped_key != two.wrapped_key
    assert one.kek_id == kek.active_id == kek_id_of(kek._keys[kek.active_id])
    assert b"value" not in one.ciphertext and "value" not in repr(one)


def test_a_wrong_kek_fails_closed() -> None:
    aad = aad_for("acme", "git_token")
    sealed = seal(LocalKek(new_key()), b"value", aad)
    with pytest.raises(Undecryptable, match="unknown KEK"):
        unseal(LocalKek(new_key()), sealed, aad)
    # A different key that claims the same id (a misconfigured vault) does not authenticate either.
    imposter = LocalKek(new_key())
    imposter._keys = {sealed.kek_id: new_key()}
    imposter._active = sealed.kek_id
    with pytest.raises(Undecryptable, match="does not authenticate"):
        unseal(imposter, sealed, aad)


@pytest.mark.parametrize(
    "aad", [aad_for("devleaps", "git_token"), aad_for("acme", "webhook_secret")], ids=["tenant", "name"]
)
def test_a_value_moved_to_another_tenant_or_name_does_not_decrypt(aad: bytes) -> None:
    kek = LocalKek(new_key())
    sealed = seal(kek, b"value", aad_for("acme", "git_token"))
    with pytest.raises(Undecryptable):
        unseal(kek, sealed, aad)


def test_a_changed_row_does_not_decrypt() -> None:
    kek = LocalKek(new_key())
    aad = aad_for("acme", "git_token")
    sealed = seal(kek, b"value", aad)
    flipped = sealed.ciphertext[:-1] + bytes([sealed.ciphertext[-1] ^ 1])
    # Flip a bit: overwriting the last byte with 0 left the key unchanged once in 256 runs.
    flipped_key = sealed.wrapped_key[:-1] + bytes([sealed.wrapped_key[-1] ^ 1])
    for broken in (
        Sealed(flipped, sealed.wrapped_key, sealed.kek_id),
        Sealed(sealed.ciphertext, flipped_key, sealed.kek_id),
        Sealed(b"\x02" + sealed.ciphertext[1:], sealed.wrapped_key, sealed.kek_id),
        Sealed(b"", sealed.wrapped_key, sealed.kek_id),
    ):
        with pytest.raises(Undecryptable):
            unseal(kek, broken, aad)


def test_kek_rotation_keeps_old_values_readable_and_rewraps_them() -> None:
    old, new = new_key(), new_key()
    aad = aad_for("acme", "git_token")
    sealed = seal(LocalKek(old), b"value", aad)
    rotating = LocalKek(new, previous=old)
    assert rotating.active_id == kek_id_of(new) and set(rotating.known_ids) == {
        kek_id_of(new),
        kek_id_of(old),
    }
    assert unseal(rotating, sealed, aad) == b"value"
    moved = rewrap(rotating, sealed, aad)
    assert moved.kek_id == kek_id_of(new) and moved.ciphertext == sealed.ciphertext
    assert unseal(LocalKek(new), moved, aad) == b"value"  # the previous key is no longer needed
    with pytest.raises(Undecryptable):
        unseal(LocalKek(new), sealed, aad)


@pytest.mark.parametrize("kek", [None, "", "   "])
def test_a_production_host_does_not_start_without_a_kek(kek: str | None) -> None:
    """TEMPA-235: without it the secret store was silently off on prd."""
    with pytest.raises(ValidationError, match=f"TEMPA_SECRETS_KEK is required on {PROD_HOST}"):
        Settings(public_url=f"https://{PROD_HOST}", production_hosts=[PROD_HOST], secrets_kek=kek)
    assert Settings(public_url="https://tempa.dev.example.com", secrets_kek=kek).public_url


def test_the_kek_comes_from_the_environment_and_a_bad_one_is_refused() -> None:
    assert kek_provider(Settings()) is None
    assert kek_provider(Settings(secrets_kek=SecretStr("  "))) is None
    key = new_key()
    urlsafe = SecretStr(base64.urlsafe_b64encode(key).decode().rstrip("="))
    provider = kek_provider(Settings(secrets_kek=urlsafe))
    assert provider is not None and provider.active_id == kek_id_of(key)
    assert key.hex() not in repr(provider) and urlsafe.get_secret_value() not in repr(provider)
    short = SecretStr(base64.b64encode(b"short-key-value").decode())
    for value, previous, message in [
        (short, None, "TEMPA_SECRETS_KEK must be 32 bytes"),
        (SecretStr("not base64 at all!"), None, "TEMPA_SECRETS_KEK is not base64"),
        (b64(key), short, "TEMPA_SECRETS_KEK_PREVIOUS must be 32 bytes"),
    ]:
        with pytest.raises(InvalidKek, match=message) as raised:
            kek_provider(Settings(secrets_kek=value, secrets_kek_previous=previous))
        assert value.get_secret_value() not in str(raised.value)


def test_a_malformed_kek_stops_tempa_api_from_starting(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.secrets_kek = SecretStr("too-short")
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    with pytest.raises(InvalidKek), TestClient(app):
        pass


# --- validation (pure) -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value", "headers", "error"),
    [
        ("github_token", TOKEN, None, "a secret name is"),
        ("mcp_credential", None, {"Authorization": "x"}, "a secret name is"),
        ("webhook_secret:extra", WEBHOOK, None, "a secret name is"),
        ("git_token:Bad Label", TOKEN, None, "a secret name is"),
        ("git_token", None, None, "takes `value`"),
        ("git_token", TOKEN + "\n", None, "one line"),
        ("webhook_secret", "short", None, "at least 16"),
        ("mcp_credential:company-docs", "Bearer x", None, "takes `headers`"),
        ("mcp_credential:company-docs", None, {"Bad Header": "x"}, "header name"),
        ("mcp_credential:company-docs", None, {"Authorization": "a\r\nb"}, "one line"),
        ("git_ssh_key", "not a key", None, "private key"),
        ("git_token", "x" * (ts.MAX_VALUE_BYTES + 1), None, "at most"),
    ],
)
def test_values_are_validated_without_echoing_them(
    name: str, value: str | None, headers: dict[str, str] | None, error: str
) -> None:
    with pytest.raises(ts.SecretError, match=error) as raised:
        ts.prepare(name, value, headers)
    for shown in [value or "", *(headers or {}).values()]:
        if len(shown) > 3:
            assert shown not in str(raised.value)


def test_an_uploaded_ssh_key_gets_its_public_key_and_fingerprint() -> None:
    generated = ts.generate_ssh_key("git_ssh_key", "acme")
    uploaded = ts.prepare("git_ssh_key:deploy", generated.value.decode(), None)
    assert uploaded.public_key is not None and uploaded.public_key.startswith("ssh-ed25519 ")
    assert uploaded.fingerprint == generated.fingerprint
    with pytest.raises(ts.SecretError, match="only a git_ssh_key"):
        ts.generate_ssh_key("git_token", "acme")


# --- the API -----------------------------------------------------------------------------------------------


@pytest.fixture
def two_tenants(app: FastAPI, settings: Settings, db: Session, tmp_path: Path) -> Settings:
    """devleaps (home) and acme, each with a live config, and the store on with a throwaway KEK."""
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    db.add(Tenant(id="acme", name="acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, CONFIG_FIXTURE, sha="devleaps-1")
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    settings.secrets_kek = b64(new_key())
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    return settings


@pytest.fixture
def everything(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Every log record at every level, to prove no value is ever logged."""
    caplog.set_level(logging.DEBUG)
    yield caplog


def stored(db: Session, tenant: str, name: str) -> TenantSecret:
    db.expire_all()
    row = db.scalar(select(TenantSecret).where(TenantSecret.tenant_id == tenant, TenantSecret.name == name))
    assert row is not None
    return row


def test_set_list_replace_and_delete_never_show_a_value(
    client: TestClient, two_tenants: Settings, db: Session, everything: pytest.LogCaptureFixture
) -> None:
    put = client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER)
    assert put.status_code == 200, put.text
    secret = put.json()["secret"]
    assert (secret["name"], secret["kind"], secret["has_value"], secret["created_by"]) == (
        "git_token",
        "git_token",
        True,
        "owner@acme.example",
    )
    assert secret["rotated_at"] is None and not secret["needs_rewrap"]

    replaced = client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN + "2"}, headers=ACME_OWNER)
    assert replaced.json()["secret"]["rotated_at"] is not None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    mcp_put = client.put(
        "/v1/tenant/secrets/mcp_credential:company-docs", json={"headers": headers}, headers=ACME_OWNER
    )
    assert mcp_put.status_code == 200, mcp_put.text

    listing = client.get("/v1/tenant/secrets", headers=ACME_OWNER)
    assert listing.status_code == 200
    body = listing.json()
    assert body["store"]["enabled"] and body["store"]["provider"] == "local"
    assert [s["name"] for s in body["secrets"]] == ["git_token", "mcp_credential:company-docs"]
    assert body["environment_fallback"] == []  # not the home tenant

    deleted = client.delete("/v1/tenant/secrets/git_token", headers=ACME_OWNER)
    assert deleted.json() == {"deleted": "git_token"}
    assert client.delete("/v1/tenant/secrets/git_token", headers=ACME_OWNER).status_code == 404

    # Audited with names only, in acme's own chain.
    rows = db.scalars(select(AuditLog).where(AuditLog.action.like("secret.%")).order_by(AuditLog.id)).all()
    assert [(r.tenant_id, r.action, r.target, r.details) for r in rows] == [
        ("acme", "secret.set", "git_token", {"name": "git_token", "kind": "git_token", "replaced": False}),
        ("acme", "secret.set", "git_token", {"name": "git_token", "kind": "git_token", "replaced": True}),
        (
            "acme",
            "secret.set",
            "mcp_credential:company-docs",
            {"name": "mcp_credential:company-docs", "kind": "mcp_credential", "replaced": False},
        ),
        ("acme", "secret.delete", "git_token", {"name": "git_token", "kind": "git_token"}),
    ]
    assert audit.verify(db).ok

    # The value is nowhere: not in a response, not in a log record, not in the database in the clear.
    for text in (put.text, replaced.text, mcp_put.text, listing.text, everything.text):
        assert "t3stT0kenValue" not in text
    row = stored(db, "acme", "mcp_credential:company-docs")
    assert b"t3stT0kenValue" not in row.ciphertext and b"t3stT0kenValue" not in row.wrapped_key


def test_a_bad_body_is_refused_without_echoing_it(client: TestClient, two_tenants: Settings) -> None:
    for body in ({"value": TOKEN, "extra": TOKEN}, {"value": 12345678901234567}, {"headers": {"A": [TOKEN]}}):
        response = client.put("/v1/tenant/secrets/git_token", json=body, headers=ACME_OWNER)
        assert response.status_code == 422
        assert "t3stT0kenValue" not in response.text and "12345678901234567" not in response.text
    response = client.put("/v1/tenant/secrets/webhook_secret", json={"value": "tooshort"}, headers=ACME_OWNER)
    assert response.status_code == 422 and "tooshort" not in response.text


def test_generate_a_deploy_key_returns_only_the_public_key(
    client: TestClient, two_tenants: Settings, db: Session, everything: pytest.LogCaptureFixture
) -> None:
    response = client.post("/v1/tenant/secrets/git_ssh_key/generate", headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    secret = response.json()["secret"]
    assert secret["public_key"].startswith("ssh-ed25519 ") and secret["public_key"].endswith(
        "tempa:acme:git_ssh_key"
    )
    assert secret["fingerprint"].startswith("SHA256:")
    assert "PRIVATE KEY" not in response.text
    # The stored private key matches the public key shown.
    private = ts.reveal(db, kek_provider(two_tenants), "acme", "git_ssh_key")
    assert private is not None and b"OPENSSH PRIVATE KEY" in private
    key = serialization.load_ssh_private_key(private, password=None)
    public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    assert secret["public_key"].startswith(public.decode())
    assert private.decode() not in everything.text
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "secret.generate")).all()
    assert entry.details == {
        "name": "git_ssh_key",
        "kind": "git_ssh_key",
        "replaced": False,
        "fingerprint": secret["fingerprint"],
    }
    refused = client.post("/v1/tenant/secrets/git_token/generate", headers=ACME_OWNER)
    assert refused.status_code == 422


@pytest.mark.parametrize("who", [LEAD, NL_ADMIN])
def test_only_platform_owners_of_the_tenant(client: TestClient, two_tenants: Settings, who: Any) -> None:
    assert client.get("/v1/tenant/secrets", headers=who).status_code == 403
    assert client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=who).status_code == 403
    assert client.post("/v1/tenant/secrets/git_ssh_key/generate", headers=who).status_code == 403
    assert client.delete("/v1/tenant/secrets/git_token", headers=who).status_code == 403
    assert client.get("/v1/tenant/secrets").status_code == 401


def test_without_a_kek_the_store_is_off(client: TestClient, two_tenants: Settings, db: Session) -> None:
    client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER)
    two_tenants.secrets_kek = None
    body = client.get("/v1/tenant/secrets", headers=ACME_OWNER).json()
    assert body["store"] == {"enabled": False, "provider": None, "kek_id": None}
    assert [s["name"] for s in body["secrets"]] == ["git_token"]  # metadata stays visible
    for response in (
        client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER),
        client.post("/v1/tenant/secrets/git_ssh_key/generate", headers=ACME_OWNER),
        client.delete("/v1/tenant/secrets/git_token", headers=ACME_OWNER),
    ):
        assert response.status_code == 503
        assert "TEMPA_SECRETS_KEK" in response.json()["detail"]
    assert ts.reveal(db, None, "acme", "git_token") is None  # reads: no secret, never a plaintext fallback


def test_the_home_tenant_sees_which_environment_secrets_apply(
    client: TestClient, two_tenants: Settings
) -> None:
    two_tenants.github_token = TOKEN
    two_tenants.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer x")}}
    body = client.get("/v1/tenant/secrets", headers=DEVLEAPS_OWNER).json()
    assert body["environment_fallback"] == ["git_token", "mcp_credential:company-docs"]
    assert "t3stT0kenValue" not in str(body)


# --- reading a secret --------------------------------------------------------------------------------------


def test_reveal_records_the_use_and_a_wrong_kek_reads_as_no_secret(
    client: TestClient, two_tenants: Settings, db: Session, everything: pytest.LogCaptureFixture
) -> None:
    client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER)
    kek = kek_provider(two_tenants)
    assert ts.reveal(db, kek, "acme", "git_token") == TOKEN.encode()
    db.commit()
    assert stored(db, "acme", "git_token").last_used_at is not None
    assert ts.reveal(db, kek, "acme", "webhook_secret") is None
    assert ts.reveal(db, LocalKek(new_key()), "acme", "git_token") is None
    assert "secret git_token does not decrypt" in everything.text
    assert "t3stT0kenValue" not in everything.text


def test_list_queries_never_select_a_value(
    client: TestClient, two_tenants: Settings, owner_engine: Engine
) -> None:
    client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER)
    statements: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", capture)
    try:
        assert client.get("/v1/tenant/secrets", headers=ACME_OWNER).status_code == 200
        with Session(owner_engine) as session:
            bind_tenant(session, "acme")
            ts.list_secrets(session, "acme")
            ts.names(session, "acme")
            row = session.scalar(select(TenantSecret))  # an ORM load defers the value columns too
            assert row is not None and row.name == "git_token"
    finally:
        event.remove(Engine, "before_cursor_execute", capture)
    secret_queries = [s for s in statements if "tenant_secrets" in s]
    assert secret_queries and not [s for s in secret_queries if "ciphertext" in s or "wrapped_key" in s]


# --- row-level security ------------------------------------------------------------------------------------


def test_a_tenant_never_sees_or_reads_another_tenants_secrets(
    client: TestClient, two_tenants: Settings, owner_engine: Engine
) -> None:
    client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER)
    client.put("/v1/tenant/secrets/webhook_secret", json={"value": WEBHOOK}, headers=DEVLEAPS_OWNER)
    assert [
        s["name"] for s in client.get("/v1/tenant/secrets", headers=DEVLEAPS_OWNER).json()["secrets"]
    ] == ["webhook_secret"]
    assert client.delete("/v1/tenant/secrets/git_token", headers=DEVLEAPS_OWNER).status_code == 404
    kek = kek_provider(two_tenants)
    with Session(owner_engine) as session:
        bind_tenant(session, "devleaps")
        assert ts.reveal(session, kek, "acme", "git_token") is None  # the row is invisible, filter or not
        assert [r.name for r in session.scalars(select(TenantSecret))] == ["webhook_secret"]
    with Session(owner_engine) as session:
        assert session.scalars(select(TenantSecret)).all() == []  # no tenant: nothing


# --- KEK rotation through the CLI --------------------------------------------------------------------------


def test_rotation_runbook(
    client: TestClient,
    two_tenants: Settings,
    db: Session,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old = two_tenants.secrets_kek
    client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER)
    client.put("/v1/tenant/secrets/webhook_secret", json={"value": WEBHOOK}, headers=DEVLEAPS_OWNER)
    # 1. Deploy with a new KEK and the old one as the previous: everything stays readable.
    two_tenants.secrets_kek, two_tenants.secrets_kek_previous = b64(new_key()), old
    rotating = kek_provider(two_tenants)
    assert rotating is not None
    assert ts.reveal(db, rotating, "acme", "git_token") == TOKEN.encode()
    db.commit()  # the recorded use; the CLI below works in its own transaction
    listed = client.get("/v1/tenant/secrets", headers=ACME_OWNER).json()["secrets"]
    assert listed[0]["needs_rewrap"]
    # 2. Re-wrap every tenant's data keys.
    monkeypatch.setattr(cli, "get_settings", lambda: two_tenants)
    assert cli.main(["rewrap", "--database-url", database_url]) == 0
    out = capsys.readouterr().out
    assert f"re-wrapped 2 data key(s) with {rotating.active_id}; 0 failed" in out
    assert f"{rotating.active_id} (active): 2 secret(s)" in out
    assert "t3stT0kenValue" not in out and "git_token" not in out
    # 3. Remove the previous key: still readable.
    two_tenants.secrets_kek_previous = None
    only_new = kek_provider(two_tenants)
    assert ts.reveal(db, only_new, "acme", "git_token") == TOKEN.encode()
    assert ts.reveal(db, only_new, "devleaps", "webhook_secret") == WEBHOOK.encode()
    assert not client.get("/v1/tenant/secrets", headers=ACME_OWNER).json()["secrets"][0]["needs_rewrap"]


def test_rewrap_without_the_previous_key_fails_loudly(
    client: TestClient,
    two_tenants: Settings,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client.put("/v1/tenant/secrets/git_token", json={"value": TOKEN}, headers=ACME_OWNER)
    two_tenants.secrets_kek = b64(new_key())  # rotated without TEMPA_SECRETS_KEK_PREVIOUS
    monkeypatch.setattr(cli, "get_settings", lambda: two_tenants)
    assert cli.main(["rewrap", "--database-url", database_url]) == 1
    assert "0 data key(s)" in capsys.readouterr().out
    two_tenants.secrets_kek = None
    assert cli.main(["status", "--database-url", database_url]) == 2


# --- MCP tools ---------------------------------------------------------------------------------------------


def test_mcp_tools_mirror_the_api(
    client: TestClient, two_tenants: Settings, db: Session, everything: pytest.LogCaptureFixture
) -> None:
    owner = ACME_OWNER["Authorization"].removeprefix("Bearer ")
    ok, body = mcp.call(client, owner, "set_tenant_secret", name="git_token", value=TOKEN)
    assert ok and body["secret"]["name"] == "git_token", body
    ok, body = mcp.call(
        client,
        owner,
        "set_tenant_secret",
        name="mcp_credential:crm",
        headers={"Authorization": "Bearer y"},
        origin="https://crm.example.com",
    )
    assert ok, body
    ok, body = mcp.call(client, owner, "generate_deploy_key")
    assert ok and body["secret"]["public_key"].startswith("ssh-ed25519 ")
    ok, body = mcp.call(client, owner, "list_tenant_secrets")
    assert ok and [s["name"] for s in body["secrets"]] == ["git_ssh_key", "git_token", "mcp_credential:crm"]
    ok, body = mcp.call(client, owner, "delete_tenant_secret", name="mcp_credential:crm")
    assert ok and body == {"deleted": "mcp_credential:crm"}
    channels = {r.channel for r in db.scalars(select(AuditLog).where(AuditLog.action.like("secret.%")))}
    assert channels == {"mcp"}
    assert "t3stT0kenValue" not in everything.text
    lead = LEAD["Authorization"].removeprefix("Bearer ")
    ok, text = mcp.call(client, lead, "list_tenant_secrets")
    assert not ok and "403" in text


# --- MCP proxy credentials ---------------------------------------------------------------------------------


def device_token(client: TestClient, settings: Settings, db: Session, tenant: str) -> str:
    side = SIDES[tenant]
    me = client.get("/v1/me", headers=auth(side.token("dev", ["grp-platform"])))
    assert me.status_code == 200, me.text
    user = db.get(User, uuid.UUID(me.json()["user_id"]))
    assert user is not None
    device = Device(user_id=user.id)
    db.add(device)
    db.commit()
    return issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id=tenant)


def session_headers(client: TestClient, token: str) -> tuple[int, Any]:
    response = client.post("/v1/mcp/session", json={"endpoint": "company-docs"}, headers=auth(token))
    return response.status_code, response.json()


def test_mcp_proxy_credentials_come_from_the_tenants_secret(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    two_tenants.mcp_urls = {"company-docs": "https://mcp.orq.ai/v1/devleaps/company-docs"}  # TEMPA-220
    two_tenants.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer installation")}}
    acme, home = (
        device_token(client, two_tenants, db, "acme"),
        device_token(client, two_tenants, db, "devleaps"),
    )
    # Another tenant never gets the installation's credentials; the home tenant falls back to them.
    status, body = session_headers(client, acme)
    assert status == 503 and "no upstream credentials" in body["detail"]
    assert session_headers(client, home)[1]["headers"] == {"Authorization": "Bearer installation"}

    for owner, value in ((ACME_OWNER, "Bearer acme-own"), (DEVLEAPS_OWNER, "Bearer home-own")):
        response = client.put(
            "/v1/tenant/secrets/mcp_credential:company-docs",
            json={"headers": {"Authorization": value}},
            headers=owner,
        )
        assert response.status_code == 200, response.text
    assert session_headers(client, acme)[1]["headers"] == {"Authorization": "Bearer acme-own"}
    assert session_headers(client, home)[1]["headers"] == {"Authorization": "Bearer home-own"}
    assert stored(db, "acme", "mcp_credential:company-docs").last_used_at is not None

    client.delete("/v1/tenant/secrets/mcp_credential:company-docs", headers=DEVLEAPS_OWNER)
    assert session_headers(client, home)[1]["headers"] == {"Authorization": "Bearer installation"}
