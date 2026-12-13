"""Restore one tenant into a running installation from its export (TEMPA-130).

How to run it, and what a restore means for RPO and RTO: docs/operations/backup-restore.md.

The source is the tenant export (`lifecycle.export_tenant`): the file an operator downloaded before a delete,
or one exported from a scratch copy of a backup (a Scaleway RDB backup or a `pg_dump` restored into a separate
database). Every other tenant stays untouched: the tenant's rows are written through a session bound to the
tenant, so row-level security refuses a row of any other tenant (`WITH CHECK`), whatever the file says. Only
what has no tenant runs in the system context: the checks that the id is free, the accounts behind the users,
and the operator's record in the home tenant.

What the export never held is not restored and is listed in the answer (`not_restored`): refresh tokens
(devices sign in again), MCP connections (clients connect again), tenant secrets (platform owners set them
again), sign-ins in flight, and the policy build output (rebuilt on first use). The loaded config snapshots,
left out of the export, are rebuilt from the restored config store.

The tenant comes back `suspended`: an operator checks it and reactivates it.

`import_tenant` (TEMPA-337) is the same write for an export made on **another installation**: moving a tenant
between the shared installation and a single-tenant one, dedicated or self-hosted (docs/operations/
dedicated.md, "Moving a tenant"). It also brings the secrets' values from the export's secrets file
(`services/tenant_transfer.py`), sealed again with this installation's KEK, takes only the pinned tenant on a
single-tenant installation, and can leave the tenant active.
"""

import base64
import secrets
import tempfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, Date, DateTime, LargeBinary, Uuid, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import Account, AuditLog, ConfigVersion, Invitation, Node, Tenant, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.secret_store import KekProvider, aad_for, kek_provider, seal
from tempa_api.services import config_store
from tempa_api.services.lifecycle import (
    ACCOUNT_COLUMNS,
    TENANT_ID,
    TENANT_TABLES,
    Conflict,
    Refused,
    TenantTable,
    refuse_taken_id,
)
from tempa_api.services.tenant_status import ACTIVE, SUSPENDED
from tempa_api.services.tenant_transfer import open_secrets
from tempa_api.tenancy import home_tenant, pinned_tenant
from tempa_config import load_and_validate

FORMAT = "tempa.tenant-export"
VERSIONS = (1,)

SKIPPED: Mapping[str, str] = {
    "device_authorizations": "sign-ins in flight; their one-time secrets are never exported",
    "tenant_secrets": "values are not in the export: the tenant's platform owners set them again (an import "
    "brings them with the secrets file, TEMPA-337)",
    "mcp_grants": "MCP connections without their codes and tokens: clients connect again",
    "config_tokens": "CI credentials, exported without their hash: platform owners make new ones (TEMPA-083)",
}
"""Exported tables that are not restored, with the reason."""
SECRETS = "tenant_secrets"

CHUNK_ROWS = 500
"""Rows per INSERT statement (a statement takes at most 65535 parameters)."""


def _table(model: type[Any]) -> TenantTable:
    return next(t for t in TENANT_TABLES if t.model is model)


@dataclass
class Restored:
    tenant_id: str
    rows: dict[str, int]
    """Rows written per table (accounts: the ones that were missing)."""
    not_restored: dict[str, str]
    snapshots: int
    """Config versions whose loaded snapshot was rebuilt from the store."""
    seconds: float
    warnings: list[str] = field(default_factory=list)
    status: str = SUSPENDED
    """The tenant's status after it arrived: suspended, or active for an import that asked for it."""


def check_export(export: Mapping[str, Any]) -> str:
    """The export's tenant id, or Refused when the document is not a tenant export this release reads."""
    if export.get("format") != FORMAT or export.get("version") not in VERSIONS:
        raise Refused(f"not a {FORMAT} document of version {', '.join(map(str, VERSIONS))}")
    tenant_id = export.get("tenant")
    if not isinstance(tenant_id, str) or not TENANT_ID.match(tenant_id):
        raise Refused("the export names no valid tenant id")
    tables = export.get("tables")
    if not isinstance(tables, dict) or not isinstance(tables.get("tenants"), list):
        raise Refused("the export has no tables")
    if [row.get("id") for row in tables["tenants"]] != [tenant_id]:
        raise Refused("the export's tenants table must hold exactly its own tenant")
    for name, rows in tables.items():
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise Refused(f"table {name!r} is not a list of rows")
        for row in rows:
            if row.get("tenant_id", tenant_id) != tenant_id:
                raise Refused(f"table {name!r} has a row of another tenant")
    return tenant_id


def _value(column: ColumnElement[Any], value: Any) -> Any:
    """A JSON value of the export as the column's Python value (the inverse of `lifecycle._json_default`)."""
    if value is None:
        return None
    kind = column.type
    if isinstance(kind, Uuid):
        return uuid.UUID(str(value))
    if isinstance(kind, DateTime):
        return datetime.fromisoformat(str(value))
    if isinstance(kind, Date):
        return date.fromisoformat(str(value))
    if isinstance(kind, LargeBinary):
        return base64.b64decode(str(value))
    return value


def _rows(table: TenantTable, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    columns = table.model.__table__.columns
    unknown = sorted({key for row in rows for key in row} - set(columns.keys()))
    if unknown:
        raise Refused(f"table {table.name!r} has columns this release does not know: {', '.join(unknown)}")
    out = [{key: _value(columns[key], value) for key, value in row.items()} for row in rows]
    if table.model is Invitation:
        # The invite links died with the delete (only their hash was stored, and it is not exported): a fresh
        # random hash keeps the row as the record of who was invited, and no link opens it.
        for row in out:
            row["token_hash"] = secrets.token_hex(32)
    if table.model is Node:
        out.sort(key=lambda r: str(r.get("path") or "").count("."))  # parents first, whatever the chunking
    if table.model is AuditLog:
        # New ids from the sequence, in the original order: the chain is over the order, not the ids.
        out.sort(key=lambda r: int(r.get("id") or 0))
        for row in out:
            row.pop("id", None)
    return out


def _restore_accounts(session: Session, export: Mapping[str, Any]) -> int:
    """The accounts behind the users that are gone (deleted with the tenant); existing ones stay as they are.
    Inside the caller's system context: accounts are global."""
    rows = [
        {key: _value(Account.__table__.c[key], row.get(key)) for key in ACCOUNT_COLUMNS if key in row}
        for row in export["tables"].get("accounts", [])
    ]
    if not rows:
        return 0
    result = session.execute(pg_insert(Account).values(rows).on_conflict_do_nothing())
    return int(getattr(result, "rowcount", 0) or 0)


def _rebuild_snapshots(session: Session, tenant_id: str, warnings: list[str]) -> int:
    """The loaded model of every published version, from its stored files (the export leaves it out)."""
    rebuilt = 0
    versions = session.scalars(
        select(ConfigVersion).where(
            ConfigVersion.tenant_id == tenant_id,
            ConfigVersion.status.in_(("live", "superseded")),
            ConfigVersion.bundle_id.is_not(None),
        )
    )
    for version in versions:
        assert version.bundle_id is not None
        bundle = config_store.load(session, tenant_id, version.bundle_id)
        with tempfile.TemporaryDirectory(prefix="tempa-restore-") as tmp:
            root = Path(tmp) / "config"
            root.mkdir()
            config_store.materialise(bundle, root)
            model, _ = load_and_validate(root)
        if model is None or model.tenant.id != tenant_id:
            warnings.append(f"config version {version.source_ref} no longer validates: no snapshot")
            continue
        version.snapshot = model.model_dump(mode="json")
        rebuilt += 1
    return rebuilt


def restore_tenant(
    session: Session, settings: Settings, export: Mapping[str, Any], operator: str
) -> Restored:
    """Write the tenant of `export` back into this installation, suspended. Commits, or changes nothing.

    `session` must be new (bound to no tenant): it is bound to the restored tenant here. Conflict when the
    tenant exists, its telemetry deletion is still pending (it would delete the restored tenant's new
    telemetry), or a row clashes with another tenant's (a verified domain, a directory claim).
    """
    return _write_tenant(session, settings, export, operator, Arrival(audit.Action.TENANT_RESTORE))


@dataclass(frozen=True)
class Arrival:
    """How a tenant arrives: restored here (TEMPA-130), or imported from another installation (TEMPA-337)."""

    action: audit.Action
    active: bool = False
    """Active at once; else suspended, for an operator to check and reactivate."""
    reason: str = "restored from an export"
    secrets: Mapping[str, bytes] | None = None
    """The values of the tenant's secrets (`tenant_transfer.open_secrets`), sealed again with this
    installation's KEK; None: the secrets are not written, as in a restore."""
    kek: KekProvider | None = None


def import_tenant(
    session: Session,
    settings: Settings,
    export: Mapping[str, Any],
    operator: str,
    *,
    secrets: Mapping[str, Any] | None = None,
    passphrase: str | None = None,
    activate: bool = False,
) -> Restored:
    """Import the tenant of an export made on another installation (TEMPA-337). Commits, or changes nothing.

    As `restore_tenant`, and besides: a single-tenant installation (TEMPA-322) takes only its pinned tenant
    (`TEMPA_TENANT_ID`), which arrives active (a suspended pinned tenant would lock its own operators out);
    `secrets` (the export's secrets file) with its `passphrase` brings the secrets' values, encrypted again
    with this installation's KEK; the audit log arrives as it was, its chain intact, and `tenant.import`
    follows it. Telemetry stays behind (ClickHouse is not in the export).
    """
    tenant_id = check_export(export)
    pinned = pinned_tenant(settings)
    if pinned is not None and pinned != tenant_id:
        raise Refused(
            f"this installation is dedicated to tenant {pinned!r} and cannot take {tenant_id!r}: set up the "
            f"single-tenant installation with TEMPA_TENANT_ID={tenant_id}"
        )
    values: Mapping[str, bytes] | None = None
    kek = kek_provider(settings)
    if secrets is not None:
        if passphrase is None:
            raise Refused("the secrets file needs its passphrase")
        if kek is None:
            raise Refused("the secrets file needs TEMPA_SECRETS_KEK on this installation to store them")
        values = open_secrets(secrets, tenant_id, passphrase)
    arrival = Arrival(
        audit.Action.TENANT_IMPORT,
        active=activate or pinned is not None,
        reason="imported from another installation",
        secrets=values,
        kek=kek,
    )
    return _write_tenant(session, settings, export, operator, arrival)


def _secret_rows(
    tenant_id: str, rows: list[dict[str, Any]], arrival: Arrival, warnings: list[str]
) -> list[dict[str, Any]]:
    """The tenant's secrets with their values sealed again under this installation's KEK; a secret the
    secrets file does not hold is left out (its platform owner sets it again)."""
    assert arrival.secrets is not None and arrival.kek is not None
    out = []
    for row in rows:
        value = arrival.secrets.get(str(row.get("name")))
        if value is None:
            warnings.append(f"secret {row.get('name')!r} is not in the secrets file: set it again")
            continue
        sealed = seal(arrival.kek, value, aad_for(tenant_id, str(row["name"])))
        out.append(
            row
            | {"ciphertext": sealed.ciphertext, "wrapped_key": sealed.wrapped_key, "kek_id": sealed.kek_id}
        )
    return out


def _write_tenant(
    session: Session, settings: Settings, export: Mapping[str, Any], operator: str, arrival: Arrival
) -> Restored:
    started = time.monotonic()
    tenant_id = check_export(export)
    tables: Mapping[str, list[dict[str, Any]]] = export["tables"]
    rows: dict[str, int] = {}
    warnings: list[str] = []
    if any(export.get("library", {}).values()):
        warnings.append("the partner's own library packs are not restored: publish them again")
    [tenant_row] = _rows(TENANT_TABLES[0], tables["tenants"])
    live = tenant_row.get("live_config_version_id")
    referenced = {
        r["account_id"] for r in _rows(_table(User), tables.get("users", [])) if r.get("account_id")
    }
    with system_context(session, "operator: restore a tenant"):
        refuse_taken_id(session, tenant_id)
        partner = tenant_row.get("partner_id")
        if partner and session.get(Tenant, partner) is None:
            warnings.append(f"partner {partner!r} no longer exists: restored without a partner")
            tenant_row["partner_id"] = None
        rows["accounts"] = _restore_accounts(session, export)
        known = set(session.scalars(select(Account.id).where(Account.id.in_(referenced))))
    bind_tenant(session, tenant_id)
    skipped = {name for name in SKIPPED if not (name == SECRETS and arrival.secrets is not None)}
    try:
        status: dict[str, Any] = (
            {"status": ACTIVE, "status_reason": None, "suspended_by": None}
            if arrival.active
            else {"status": SUSPENDED, "status_reason": arrival.reason, "suspended_by": "operator"}
        )
        tenant_row |= status | {"status_changed_at": datetime.now(UTC), "live_config_version_id": None}
        session.execute(insert(Tenant).values(tenant_row))
        rows["tenants"] = 1
        for table in TENANT_TABLES[1:]:
            if not table.exported or table.name in skipped:
                continue
            values = _rows(table, tables.get(table.name, []))
            if table.name == SECRETS:
                values = _secret_rows(tenant_id, values, arrival, warnings)
            if table.model is User:
                for row in values:
                    if row.get("account_id") is not None and row["account_id"] not in known:
                        row["account_id"] = None  # adopted again at the person's next sign-in
            for start in range(0, len(values), CHUNK_ROWS):
                session.execute(insert(table.model).values(values[start : start + CHUNK_ROWS]))
            rows[table.name] = len(values)
        if live is not None:
            session.execute(update(Tenant).where(Tenant.id == tenant_id).values(live_config_version_id=live))
        snapshots = _rebuild_snapshots(session, tenant_id, warnings)
        details = {"rows": rows, "exported_at": export.get("exported_at"), "not_restored": sorted(skipped)}
        audit.record(
            session,
            tenant_id=tenant_id,
            actor=operator,
            action=arrival.action,
            target=tenant_id,
            details={"by_operator": True, "exported_at": export.get("exported_at")},
        )
        if home_tenant(settings) != tenant_id:
            with system_context(session, "operator: restore a tenant"):
                audit.record(
                    session,
                    tenant_id=home_tenant(settings),
                    actor=operator,
                    action=arrival.action,
                    target=tenant_id,
                    details=details,
                )
        session.commit()
    except DBAPIError as exc:
        session.rollback()
        reason = str(exc.orig).splitlines()[0] if exc.orig else type(exc).__name__
        raise Conflict(
            f"restore of {tenant_id!r} refused by the database, nothing written: {reason}"
        ) from exc
    not_restored = {name: SKIPPED[name] for name in sorted(skipped)}
    not_restored |= {t.name: t.why_not_exported for t in TENANT_TABLES if not t.exported}
    not_restored["library"] = "a partner's own library packs: published again by the partner"
    seconds = round(time.monotonic() - started, 3)
    arrived = ACTIVE if arrival.active else SUSPENDED
    return Restored(tenant_id, rows, not_restored, snapshots, seconds, warnings, arrived)
