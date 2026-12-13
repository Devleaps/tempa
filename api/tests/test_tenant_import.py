"""Moving a tenant between installations (TEMPA-337): the secrets file, the import, and a round trip from the
shared installation ("Cloud", the test database) to a dedicated one ("Community", a fresh scratch database
with its own KEK) and back, on real Postgres under row-level security.

The fixtures are tests/test_lifecycle.py's (`full`: acme with rows in every tenant table).
"""

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Tenant, TenantSecret
from tempa_api.db.rls import bind_tenant
from tempa_api.restore import drill
from tempa_api.restore.__main__ import main
from tempa_api.routes.operator import get_telemetry_writer
from tempa_api.secret_store import LocalKek, kek_provider, parse_kek
from tempa_api.services import lifecycle, tenant_secrets
from tempa_api.services.lifecycle import TENANT_TABLES, Refused
from tempa_api.services.tenant_restore import SKIPPED, import_tenant
from tempa_api.services.tenant_transfer import open_secrets, seal_secrets, seal_values
from tests.conftest import TEST_DATABASE_URL
from tests.test_lifecycle import (  # noqa: F401 - fixtures
    ACME_OWNER,
    OPERATOR,
    OPERATOR_EMAIL,
    FakeWriter,
    counts,
    export_of,
    full,
    purge_job,
    world,
)

KEK_CLOUD = base64.b64encode(bytes(range(32))).decode()
KEK_COMMUNITY = base64.b64encode(bytes(range(100, 132))).decode()
PHRASE = "not-a-real-passphrase-0001"
TOKEN = b"not-a-real-secret"
NOT_IMPORTED = (set(SKIPPED) - {"tenant_secrets"}) | {t.name for t in TENANT_TABLES if not t.exported}
MINIMAL = {
    "format": "tempa.tenant-export",
    "version": 1,
    "tenant": "acme",
    "tables": {"tenants": [{"id": "acme"}]},
}


# --- the secrets file (no database) ----------------------------------------------------------------------


def test_a_secrets_file_opens_with_its_passphrase_for_its_tenant_only() -> None:
    document = seal_values({"git_token": TOKEN, "webhook_secret": b"w"}, "acme", PHRASE)
    assert document["names"] == ["git_token", "webhook_secret"] and document["count"] == 2
    assert TOKEN.decode() not in json.dumps(document)
    assert open_secrets(document, "acme", PHRASE) == {"git_token": TOKEN, "webhook_secret": b"w"}
    with pytest.raises(Refused, match="does not open"):
        open_secrets(document, "acme", PHRASE + "x")
    with pytest.raises(Refused, match="for tenant 'acme'"):
        open_secrets(document, "globex", PHRASE)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(ciphertext=base64.b64encode(b"x" * 40).decode()), "does not open"),
        (lambda d: d.update(tenant="globex"), "for tenant 'globex'"),
        (lambda d: d["kdf"].update(n=2**24), "outside what Tempa accepts"),
        (lambda d: d["kdf"].update(name="pbkdf2"), "no scrypt"),
        (lambda d: d.update(format="other"), "not a tempa.tenant-secrets"),
        (lambda d: d.update(nonce="not base64!"), "not base64"),
    ],
    ids=["tampered", "other-tenant", "costly-kdf", "other-kdf", "format", "nonce"],
)
def test_a_changed_or_foreign_secrets_file_is_refused(change: Any, message: str) -> None:
    document = seal_values({"git_token": TOKEN}, "acme", PHRASE)
    change(document)
    with pytest.raises(Refused, match=message):
        open_secrets(document, "acme", PHRASE)


def test_a_short_passphrase_is_refused() -> None:
    with pytest.raises(Refused, match="16 to"):
        seal_values({}, "acme", "too short")


def test_the_command_line_refuses_a_wrong_confirm_and_a_missing_kek(tmp_path: Path) -> None:
    export = tmp_path / "acme.json"
    export.write_text(json.dumps(MINIMAL))
    assert (
        main(["import", "--export", str(export), "--operator", "o@example.com", "--confirm", "globex"]) == 2
    )
    out = tmp_path / "acme.secrets.json"
    assert main(["export-secrets", "--tenant", "acme", "--out", str(out)]) == 2
    assert not out.exists()


def test_a_dedicated_installation_takes_only_its_own_tenant() -> None:
    settings = Settings(dedicated_tenant="globex")
    with pytest.raises(Refused, match="TEMPA_TENANT_ID=acme"):
        import_tenant(Session(), settings, MINIMAL, OPERATOR_EMAIL)


def test_secrets_need_their_passphrase_and_a_kek() -> None:
    document = seal_values({"git_token": TOKEN}, "acme", PHRASE)
    with pytest.raises(Refused, match="needs its passphrase"):
        import_tenant(Session(), Settings(secrets_kek=SecretStr(KEK_CLOUD)), MINIMAL, "o", secrets=document)
    with pytest.raises(Refused, match="TEMPA_SECRETS_KEK"):
        import_tenant(Session(), Settings(), MINIMAL, "o", secrets=document, passphrase=PHRASE)
    with pytest.raises(Refused, match="does not open"):
        import_tenant(
            Session(),
            Settings(secrets_kek=SecretStr(KEK_CLOUD)),
            MINIMAL,
            "o",
            secrets=document,
            passphrase="another passphrase that is long",
        )


# --- through the operator API --------------------------------------------------------------------------


@pytest.fixture
def cloud(
    full: dict[str, Any],  # noqa: F811 - the fixture
    settings: Settings,
    owner_engine: Engine,
    app: FastAPI,
) -> Settings:
    """acme on the shared installation with a real secret, sealed with the installation's KEK."""
    settings.secrets_kek = SecretStr(KEK_CLOUD)
    app.dependency_overrides[get_telemetry_writer] = FakeWriter
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        tenant_secrets.put(
            session, kek_provider(settings), "acme", "git_token", tenant_secrets.Prepared(TOKEN), "someone"
        )
        session.commit()
    return settings


@pytest.fixture
def community() -> Iterator[Engine]:
    """A fresh installation: its own database (a scratch one on the test server), migrated, nothing in it."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEMPA_TEST_DATABASE_URL is not set")
    with drill.scratch_database(drill.local_url(TEST_DATABASE_URL)) as url:
        drill.migrate(url)
        engine = create_engine(url)
        try:
            yield engine
        finally:
            engine.dispose()


def secret_of(engine: Engine, kek: str) -> bytes | None:
    with Session(engine) as session:
        bind_tenant(session, "acme")
        return tenant_secrets.reveal(session, LocalKek(parse_kek(kek, "KEK")), "acme", "git_token")


def chain(engine: Engine) -> list[tuple[str, str]]:
    """acme's audit log in order: (action, hash), after checking that its chain verifies."""
    with Session(engine) as session:
        bind_tenant(session, "acme")
        assert audit.verify(session).ok
        rows = session.scalars(select(AuditLog).where(AuditLog.tenant_id == "acme").order_by(AuditLog.id))
        return [(row.action, row.hash) for row in rows]


def ids(export: dict[str, Any]) -> dict[str, list[str]]:
    """The row ids per table: what must arrive unchanged (the audit log is renumbered, its chain is not)."""
    return {
        name: sorted(str(row["id"]) for row in rows)
        for name, rows in export["tables"].items()
        if name not in NOT_IMPORTED | {"audit_log"} and rows and "id" in rows[0]
    }


def test_a_tenant_moves_to_a_dedicated_installation_and_back(
    client: TestClient, cloud: Settings, community: Engine, owner_engine: Engine, db: Session
) -> None:
    # Out of the shared installation: the export and the secrets file, both audited, no value in either.
    export = export_of(client.post("/v1/operator/tenants/acme/export", headers=OPERATOR))
    sealed = client.post(
        "/v1/operator/tenants/acme/export/secrets", json={"passphrase": PHRASE}, headers=OPERATOR
    )
    assert sealed.status_code == 200, sealed.text
    assert TOKEN.decode() not in sealed.text and "attachment" in sealed.headers["content-disposition"]
    sealed_file = sealed.json()
    assert sealed_file["names"] == ["git_token"]

    # Into the dedicated installation (Community): its own KEK, the pinned tenant, active at once.
    dedicated = Settings(database_url="unused", dedicated_tenant="acme", secrets_kek=SecretStr(KEK_COMMUNITY))
    with Session(community, expire_on_commit=False) as session:
        arrived = import_tenant(
            session, dedicated, export, OPERATOR_EMAIL, secrets=sealed_file, passphrase=PHRASE
        )
    assert arrived.status == "active" and "tenant_secrets" not in arrived.not_restored, arrived
    assert set(arrived.not_restored) >= NOT_IMPORTED and arrived.warnings == []
    there = drill.counts(community, "acme")
    for name, rows in export["tables"].items():
        if name in ("accounts", "audit_log") or name in NOT_IMPORTED:
            continue
        assert there[name] == len(rows), name
    # The audit log arrives as it was, its chain unbroken, and the import follows it.
    moved = chain(community)
    assert [h for _, h in moved[:-1]] == [r["hash"] for r in export["tables"]["audit_log"]]
    assert moved[-1][0] == "tenant.import"
    # The secret opens with the dedicated installation's own KEK, and only with it.
    assert secret_of(community, KEK_COMMUNITY) == TOKEN
    assert secret_of(community, KEK_CLOUD) is None

    # And back (Cloud): the dedicated installation exports, the shared one deletes its old copy and imports.
    with Session(community) as session:
        bind_tenant(session, "acme")
        back = json.loads(b"".join(lifecycle.export_tenant(session, "acme", OPERATOR_EMAIL)))
        back_secrets = seal_secrets(session, kek_provider(dedicated), "acme", PHRASE)  # type: ignore[arg-type]
    assert ids(back) == ids(export)
    assert client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR).status_code == 200
    gone = client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR)
    assert gone.status_code == 200, gone.text
    purge_job(owner_engine)
    body = {
        "export": back,
        "confirm": "acme",
        "secrets": back_secrets,
        "passphrase": PHRASE,
        "activate": True,
    }
    imported = client.post("/v1/operator/tenants/import", json=body, headers=OPERATOR)
    assert imported.status_code == 201, imported.text
    assert imported.json()["status"] == "active" and imported.json()["rows"]["users"] == len(
        back["tables"]["users"]
    )
    assert secret_of(owner_engine, KEK_CLOUD) == TOKEN
    home = chain(owner_engine)
    assert [h for _, h in home[:-1]] == [h for _, h in moved]  # the whole history, both moves included
    assert [a for a, _ in home[-2:]] == ["tenant.import", "tenant.import"]
    db.expire_all()
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.status == "active" and tenant.live_config_version_id is not None
    assert client.get("/v1/me", headers=ACME_OWNER).json()["tenant"] == "acme"


def test_an_import_never_overwrites_a_tenant(client: TestClient, cloud: Settings, db: Session) -> None:
    export = export_of(client.post("/v1/operator/tenants/acme/export", headers=OPERATOR))
    body = {"export": export, "confirm": "acme"}
    response = client.post("/v1/operator/tenants/import", json=body, headers=OPERATOR)
    assert response.status_code == 409 and "exists already" in response.text
    wrong = client.post("/v1/operator/tenants/import", json=body | {"confirm": "globex"}, headers=OPERATOR)
    assert wrong.status_code == 400 and "confirm" in wrong.text


def test_only_operators_import_or_export_secrets(client: TestClient, cloud: Settings) -> None:
    body = {"export": MINIMAL, "confirm": "acme"}
    assert client.post("/v1/operator/tenants/import", json=body, headers=ACME_OWNER).status_code == 403
    secrets = client.post(
        "/v1/operator/tenants/acme/export/secrets", json={"passphrase": PHRASE}, headers=ACME_OWNER
    )
    assert secrets.status_code == 403


def test_the_secrets_export_needs_a_kek_and_a_long_passphrase(
    client: TestClient, cloud: Settings, db: Session
) -> None:
    short = client.post(
        "/v1/operator/tenants/acme/export/secrets", json={"passphrase": "short"}, headers=OPERATOR
    )
    assert short.status_code == 422
    unknown = client.post(
        "/v1/operator/tenants/nobody/export/secrets", json={"passphrase": PHRASE}, headers=OPERATOR
    )
    assert unknown.status_code == 404
    cloud.secrets_kek = None
    off = client.post(
        "/v1/operator/tenants/acme/export/secrets", json={"passphrase": PHRASE}, headers=OPERATOR
    )
    assert off.status_code == 503


def test_a_secret_this_kek_cannot_open_refuses_the_secrets_export(
    client: TestClient, cloud: Settings, db: Session
) -> None:
    secret = db.scalar(select(TenantSecret).where(TenantSecret.tenant_id == "acme"))
    assert secret is not None
    cloud.secrets_kek = SecretStr(KEK_COMMUNITY)  # as if the KEK were lost and replaced
    response = client.post(
        "/v1/operator/tenants/acme/export/secrets", json={"passphrase": PHRASE}, headers=OPERATOR
    )
    assert response.status_code == 400 and "does not decrypt" in response.text
