"""Per-tenant restore (TEMPA-130): export, delete, restore and verify on real Postgres, under RLS.

`acme` is exported by the operator, deleted, and written back from the file into the running installation
while `devleaps` keeps working; the restore session is bound to acme, so the database itself refuses any row
of another tenant. The fixtures are tests/test_lifecycle.py's (`full`: rows in every tenant table).
"""

import copy
import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import (
    Account,
    ConfigVersion,
    Invitation,
    Node,
    TelemetryDeletion,
    Tenant,
    User,
)
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.operator import get_telemetry_writer
from tempa_api.services.lifecycle import TENANT_TABLES, Conflict, Refused
from tempa_api.services.tenant_restore import SKIPPED, Restored, restore_tenant
from tests.test_lifecycle import (  # noqa: F401 - fixtures
    ACME_OWNER,
    OPERATOR,
    OPERATOR_EMAIL,
    FakeWriter,
    audit_rows,
    counts,
    export_of,
    full,
    purge_job,
    world,
)

NOT_RESTORED = set(SKIPPED) | {t.name for t in TENANT_TABLES if not t.exported}


@pytest.fixture
def deleted(
    client: TestClient,
    app: FastAPI,
    full: dict[str, Any],  # noqa: F811 - the fixture
    db: Session,
    owner_engine: Engine,
) -> dict[str, Any]:
    """acme exported and then deleted by the operator (its telemetry deletion done), with its counts
    before."""
    app.dependency_overrides[get_telemetry_writer] = FakeWriter
    assert client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR).status_code == 200
    before = {"acme": counts(db, "acme"), "devleaps": counts(db, "devleaps")}
    export = export_of(client.post("/v1/operator/tenants/acme/export", headers=OPERATOR))
    gone = client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR)
    assert gone.status_code == 200 and gone.json()["telemetry"] == "deleted", gone.text
    purge_job(owner_engine)  # the audit log and the tenant row go with the purge job (TEMPA-227)
    assert counts(db, "acme") == {name: 0 for name in before["acme"]}
    return {"export": export, "before": before, "home_after_delete": counts(db, "devleaps")}


def restore(owner_engine: Engine, settings: Settings, export: dict[str, Any]) -> Restored:
    """As the operator's command does: a new session as tempa-api's role (RLS in force), no system context."""
    with Session(owner_engine, expire_on_commit=False) as session:
        return restore_tenant(session, settings, export, OPERATOR_EMAIL)


def test_export_delete_restore_brings_the_tenant_back_and_touches_no_other(
    client: TestClient, deleted: dict[str, Any], owner_engine: Engine, settings: Settings, db: Session
) -> None:
    before = deleted["before"]["acme"]
    restored = restore(owner_engine, settings, deleted["export"])

    after = counts(db, "acme")
    expected = {name: (0 if name in NOT_RESTORED else count) for name, count in before.items()}
    # The file holds the export's own audit entry too; the restore adds its entry on top.
    exported_audit = len(deleted["export"]["tables"]["audit_log"])
    assert exported_audit == before["audit_log"] + 1
    expected["audit_log"] = exported_audit + 1
    # Every exported row is back, the rest is listed as not restored.
    assert after == expected
    assert set(restored.not_restored) >= NOT_RESTORED
    assert restored.rows["users"] == before["users"] and restored.seconds > 0

    # The other tenant: untouched, except the operator's restore entry in the home tenant's log.
    home = counts(db, "devleaps")
    assert home == deleted["home_after_delete"] | {"audit_log": deleted["home_after_delete"]["audit_log"] + 1}
    [entry] = audit_rows(db, "devleaps", "tenant.restore")
    assert entry.target == "acme" and entry.details["rows"]["users"] == before["users"]
    assert [e.actor for e in audit_rows(db, "acme", "tenant.restore")] == [OPERATOR_EMAIL]

    # Every tenant's audit chain verifies, acme's restored one included.
    result = audit.verify(db)
    assert result.ok, result
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        assert audit.verify(session).ok

    # The accounts only acme used are back; the live config has its snapshot again.
    db.expire_all()
    assert (
        db.scalar(select(func.count()).select_from(Account).where(Account.email == "owner@acme.example")) == 1
    )
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.status == "suspended" and tenant.live_config_version_id is not None
    live = db.get(ConfigVersion, tenant.live_config_version_id)
    assert live is not None and live.snapshot is not None and restored.snapshots >= 1
    # No invite link of before opens the restored invitation.
    old_hashes = {r["token_hash"] for r in deleted["export"]["tables"]["invitations"] if "token_hash" in r}
    assert old_hashes == set()
    assert all(
        len(i.token_hash) == 64 for i in db.scalars(select(Invitation).where(Invitation.tenant_id == "acme"))
    )

    # The operator reactivates it and its people work again.
    assert client.post("/v1/operator/tenants/acme/reactivate", headers=OPERATOR).status_code == 200
    me = client.get("/v1/me", headers=ACME_OWNER)
    assert me.status_code == 200 and me.json()["tenant"] == "acme", me.text
    assert client.get("/v1/config/versions", headers=ACME_OWNER).status_code == 200


def test_a_tenant_that_exists_is_never_overwritten(
    world: dict[str, Any],  # noqa: F811 - the fixture
    client: TestClient,
    owner_engine: Engine,
    settings: Settings,
    db: Session,
) -> None:
    export = export_of(client.post("/v1/operator/tenants/acme/export", headers=OPERATOR))
    before = counts(db, "acme")
    with pytest.raises(Conflict, match="exists already"):
        restore(owner_engine, settings, export)
    assert counts(db, "acme") == before


def test_a_pending_telemetry_deletion_blocks_the_restore(
    deleted: dict[str, Any], owner_engine: Engine, settings: Settings, db: Session
) -> None:
    db.add(TelemetryDeletion(tenant_id="acme", requested_by="ops"))
    db.commit()
    with pytest.raises(Conflict, match="telemetry"):
        restore(owner_engine, settings, deleted["export"])
    assert counts(db, "acme")["tenants"] == 0


def test_rls_refuses_a_row_of_another_tenant_and_nothing_is_written(
    deleted: dict[str, Any], owner_engine: Engine, settings: Settings, db: Session
) -> None:
    """A row smuggled into the file without a tenant column of its own (a member of a devleaps user) is
    refused by the database itself, and the whole restore rolls back."""
    export = copy.deepcopy(deleted["export"])
    user = db.scalar(select(User.id).where(User.tenant_id == "devleaps"))
    node = db.scalar(select(Node.id).where(Node.tenant_id == "devleaps"))
    assert user is not None and node is not None
    export["tables"]["members"].append(
        {"user_id": str(user), "node_id": str(node), "role": "platform_owner", "source": "manual"}
    )
    home_before = counts(db, "devleaps")
    with pytest.raises(Conflict, match="refused by the database"):
        restore(owner_engine, settings, export)
    assert counts(db, "acme") == {name: 0 for name in home_before}
    assert counts(db, "devleaps") == home_before


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda e: e.update(format="other"), "not a tempa.tenant-export"),
        (lambda e: e.update(tenant="Not A Slug"), "no valid tenant id"),
        (lambda e: e["tables"]["nodes"].append({"tenant_id": "devleaps"}), "another tenant"),
        (lambda e: e["tables"]["nodes"][0].update(unknown_column=1), "does not know"),
    ],
    ids=["format", "tenant-id", "foreign-row", "unknown-column"],
)
def test_a_document_that_is_no_export_of_this_release_is_refused(
    deleted: dict[str, Any], owner_engine: Engine, settings: Settings, db: Session, change: Any, message: str
) -> None:
    export = json.loads(json.dumps(deleted["export"]))
    change(export)
    with pytest.raises(Refused, match=message):
        restore(owner_engine, settings, export)
    assert counts(db, "acme")["tenants"] == 0
