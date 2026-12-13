"""Exporting and verifying the audit log (TEMPA-133)."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.audit import export
from tempa_api.db.models import AuditLog, ConfigVersion
from tests.auth_helpers import auth, entra_token
from tests.test_tenant_isolation import SIDES
from tests.test_tenant_isolation import world as world  # noqa: F401 (devleaps and acme)

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
FIXTURE = Path(__file__).parents[2] / "client" / "test" / "fixtures" / "audit-export.jsonl"


@pytest.fixture
def signed_in(client: TestClient, published: ConfigVersion) -> None:
    """devleaps live, and the owner signed in once (their first request records a role.change)."""
    assert client.get("/v1/me", headers=auth(OWNER)).status_code == 200


def write(db: Session, tenant: str = "devleaps", n: int = 5) -> list[AuditLog]:
    rows = [
        audit.record(
            db,
            tenant_id=tenant,
            actor=f"a{i}@{tenant}.example",
            action=audit.Action.DEVICE_REVOKE if i % 2 else audit.Action.LOGIN,
            target=None if i == 0 else f"t{i}",
            node=("devleaps", "opco-nl") if i == 3 else None,
            details={"i": i, "naïve": "é ✓", "nested": {"b": [1, 2], "a": None}},
        )
        for i in range(n)
    ]
    db.commit()
    return rows


def get_export(client: TestClient, token: str = OWNER, **params: Any) -> Any:
    return client.get("/v1/tenant/audit/export", headers=auth(token), params=params)


def head_of(response: Any) -> str:
    return str(response.headers["x-tempa-chain-head"].split(":", 1)[1])


# --- the export ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["jsonl", "csv"])
def test_the_whole_log_exports_in_chain_order_and_verifies_offline(
    client: TestClient, signed_in: None, db: Session, fmt: str
) -> None:
    rows = write(db)
    response = get_export(client, format=fmt)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(export.MEDIA_TYPES[fmt])
    assert f'filename="tempa-audit-devleaps-0.{fmt}"' in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    entries = export.parse(response.text)
    # The rows before the export (the sign-in's role.change first), oldest first; the export's own entry
    # comes after them.
    assert [e["id"] for e in entries[1:]] == [r.id for r in rows]
    written = entries[1:]
    assert written[0]["target"] is None and written[3]["node_path"] and written[2]["node_path"] is None
    assert written[1]["details"]["naïve"] == "é ✓"
    result = export.check(entries, strict=True, head=head_of(response))
    assert (result.ok, result.rows, result.links, result.from_genesis) == (True, 6, 5, True)


def test_pages_join_into_one_chain(client: TestClient, signed_in: None, db: Session) -> None:
    write(db, n=5)
    first = get_export(client, limit=3)
    assert first.headers["x-tempa-next-after"]
    rest = get_export(client, limit=10, after=first.headers["x-tempa-next-after"])
    # The first page's own audit.export entry is in the second page: the chain continues through it.
    entries = export.parse(first.text) + export.parse(rest.text)
    assert [e["action"] for e in entries][-1] == "audit.export"
    assert export.check(entries, strict=True).ok
    assert "x-tempa-next-after" not in rest.headers


def test_a_filtered_export_verifies_row_by_row_with_gaps(
    client: TestClient, signed_in: None, db: Session
) -> None:
    write(db, n=5)
    entries = export.parse(get_export(client, action="device.revoke").text)
    assert [e["action"] for e in entries] == ["device.revoke", "device.revoke"]
    result = export.check(entries)
    assert result.ok and result.links == 0 and len(result.gaps) == 1 and not result.from_genesis
    strict = export.check(entries, strict=True)
    assert (strict.ok, strict.reason) == (False, "the export does not start at the genesis")


def test_an_edited_removed_or_reordered_row_fails_the_check(
    client: TestClient, signed_in: None, db: Session
) -> None:
    write(db, n=4)
    response = get_export(client)
    entries = export.parse(response.text)
    edited = [dict(e) for e in entries]
    edited[1]["actor"] = "mallory@example.com"
    assert export.check(edited).reason == "row content does not match its hash"
    assert export.check(edited).broken_at == entries[1]["id"]
    removed = entries[:1] + entries[2:]
    assert export.check(removed).ok  # each row is intact; the gap shows
    assert export.check(removed, strict=True).reason == "prev_hash does not match the previous row"
    assert export.check(entries[1:], head=head_of(response), strict=False).ok
    assert export.check(entries[:-1], head=head_of(response)).reason == "the last row is not the chain head"
    assert export.check([entries[1], entries[0]]).reason == "rows are out of order"
    detail = [dict(e) for e in entries]
    detail[2]["details"] = {**detail[2]["details"], "i": 99}
    assert not export.check(detail).ok


def test_a_file_that_is_no_export_is_refused() -> None:
    with pytest.raises(export.ExportFormatError, match="line 2 is not JSON"):
        export.parse('{"id": 1}\nnot json\n')
    with pytest.raises(export.ExportFormatError, match="the CSV header"):
        export.parse("a,b\n1,2\n")
    assert str(export.check([{"id": 1}]).reason).startswith("a row without tenant_id, at")


def test_the_json_format_for_mcp(client: TestClient, signed_in: None, db: Session) -> None:
    rows = write(db, n=2)
    body = get_export(client, format="json").json()
    assert body["tenant"] == "devleaps" and body["next_after"] is None
    assert [e["id"] for e in body["entries"]][1:] == [r.id for r in rows]
    assert body["head"] == {"id": rows[-1].id, "hash": rows[-1].hash}
    assert export.check(body["entries"], strict=True, head=body["head"]["hash"]).ok


def test_the_export_is_audited(client: TestClient, signed_in: None, db: Session) -> None:
    rows = write(db, n=2)
    get_export(client, format="csv", actor="a1@devleaps.example", limit=10)
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "audit.export"))
    assert entry is not None and entry.actor == "owner@example.com" and entry.channel == "api"
    one = rows[1].id
    assert entry.details == {
        "format": "csv",
        "filters": ["actor"],
        "after": 0,
        "rows": 1,
        "first": one,
        "last": one,
    }


def test_only_platform_owners_export(client: TestClient, signed_in: None, db: Session) -> None:
    write(db, n=1)
    for token in (AUDITOR, NL_ADMIN, LEAD):
        assert get_export(client, token).status_code == 403
    assert client.get("/v1/tenant/audit/export").status_code == 401
    assert get_export(client, format="xml").status_code == 422
    assert get_export(client, limit=5001).status_code == 422
    assert db.scalar(select(AuditLog).where(AuditLog.action == "audit.export")) is None


def test_a_tenant_exports_only_its_own_chain(
    client: TestClient,
    world: dict[str, Any],  # noqa: F811
    db: Session,
) -> None:
    write(db, "acme", n=3)
    write(db, "devleaps", n=3)
    for tenant, side in SIDES.items():
        response = client.get("/v1/tenant/audit/export", headers=side.owner)
        entries = export.parse(response.text)
        assert entries and {e["tenant_id"] for e in entries} == {tenant}
        assert export.check(entries, strict=True, head=head_of(response)).ok


# --- verification online ------------------------------------------------------------------------------------


def test_verify_checks_the_tenants_own_chain(
    client: TestClient,
    world: dict[str, Any],  # noqa: F811
    db: Session,
    engine: Engine,
) -> None:
    write(db, "acme", n=2)
    write(db, "devleaps", n=2)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            text("UPDATE audit_log SET actor = 'mallory' WHERE tenant_id = 'acme' AND actor LIKE 'a1@%'")
        )
    devleaps = client.get("/v1/tenant/audit/verify", headers=SIDES["devleaps"].owner).json()
    assert devleaps["ok"] is True and devleaps["checked"] > 0 and devleaps["head"]["hash"]
    acme = client.get("/v1/tenant/audit/verify", headers=SIDES["acme"].owner).json()
    assert acme["ok"] is False and acme["reason"] == "row content does not match its hash"


def test_verify_is_for_readers_of_the_whole_tenant(client: TestClient, signed_in: None) -> None:
    assert client.get("/v1/tenant/audit/verify", headers=auth(AUDITOR)).json()["ok"] is True
    assert client.get("/v1/tenant/audit/verify", headers=auth(NL_ADMIN)).status_code == 403
    assert client.get("/v1/tenant/audit/verify", headers=auth(LEAD)).status_code == 403


# --- one fixture for this check and `tempa audit verify` ---------------------------------------------------


def test_the_cli_fixture_is_a_real_export() -> None:
    """client/test/fixtures/audit-export.jsonl was exported by this module; the CLI's verifier checks the same
    file (client/test/audit.test.ts), so the two implementations of the canonical form cannot drift."""
    entries = export.parse(FIXTURE.read_text())
    assert export.check(entries, strict=True).ok
    for entry in entries:
        assert audit.digest_fields(entry["prev_hash"], entry) == entry["hash"]
    assert any(e["target"] is None for e in entries) and any(e["node_path"] for e in entries)
    assert any(any(ord(c) > 127 for c in json.dumps(e["details"], ensure_ascii=False)) for e in entries)
