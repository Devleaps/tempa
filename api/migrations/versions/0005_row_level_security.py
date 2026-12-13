"""row-level security on every tenant table, audit hash chain per tenant

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-01

TEMPA-051. Every table that holds tenant data gets ENABLE and FORCE ROW LEVEL SECURITY (tempa-api connects as
the table owner, which bypasses RLS without FORCE) and one policy `tenant_isolation` for all commands:

- tables with a tenant column: `tempa.system = on` or `tenant_id = tempa.tenant_id` (`tenants`: its own row);
- members, devices, refresh_tokens, assignments and profiles have no tenant column: a row is visible when its
  parent rows are (an EXISTS on the parent, which RLS filters in turn). No new columns, nothing to backfill and
  nothing the app has to keep consistent; the parents are looked up by primary key.

Both settings are transaction-local and come from `tempa_api.db.rls`. Without either, tenant tables are empty
and refuse inserts. Superusers and BYPASSRLS roles still see everything; tempa-api's role is neither.

The audit log hash chain becomes one chain per tenant (RLS hides the other tenants' rows from a tenant's chain
check). Rows that do not chain to their tenant's previous row are re-chained; with one tenant in the log
(Devleaps until now) the global chain already is that tenant's chain and nothing is rewritten. A rewrite first
verifies the old chain and refuses to run on a broken one, so a migration never launders tampering. The
append-only trigger is disabled for the rewrite only, inside this transaction.

Idempotent: policies are dropped and recreated, ENABLE/FORCE are no-ops when set, re-chaining only touches rows
that need it. Alembic's env.py runs migrations in the system context, so the rewrite sees every tenant's rows.
Downgrade removes the policies and RLS and re-chains the log into one global chain again.
"""

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC
from typing import Any

from alembic import op
from sqlalchemy import text

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
SYSTEM = "current_setting('tempa.system', true) = 'on'"
TENANT = "current_setting('tempa.tenant_id', true)"

DIRECT: dict[str, str] = {
    "tenants": "id",
    "nodes": "tenant_id",
    "repos": "tenant_id",
    "users": "tenant_id",
    "config_versions": "tenant_id",
    "assets": "tenant_id",
    "kill_list": "tenant_id",
    "audit_log": "tenant_id",
    "device_authorizations": "tenant_id",
}
"""Tables with their own tenant column."""

THROUGH_PARENT: dict[str, list[tuple[str, str]]] = {
    "members": [("users", "user_id"), ("nodes", "node_id")],
    "devices": [("users", "user_id")],
    "refresh_tokens": [("devices", "device_id")],
    "assignments": [("config_versions", "config_version_id"), ("nodes", "node_id")],
    "profiles": [("users", "user_id"), ("config_versions", "config_version_id")],
}
"""Tables without a tenant column: (parent table, foreign key column), all of which must be visible."""

GENESIS = "0" * 64


def _condition(table: str) -> str:
    if table in DIRECT:
        return f"{SYSTEM} OR {DIRECT[table]} = {TENANT}"
    parents = " AND ".join(
        f"EXISTS (SELECT 1 FROM {parent} p WHERE p.id = {table}.{column})"
        for parent, column in THROUGH_PARENT[table]
    )
    return f"{SYSTEM} OR ({parents})"


# --- audit chain (a frozen copy of tempa_api.audit's canonical form, so this migration never changes) -------


def _canonical(row: Any) -> str:
    return json.dumps(
        {
            "tenant_id": row.tenant_id,
            "at": row.at.astimezone(UTC).isoformat(),
            "actor": row.actor,
            "action": row.action,
            "target": row.target,
            "node_path": row.node_path,
            "channel": row.channel,
            "details": row.details,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _digest(prev_hash: str, row: Any) -> str:
    return hashlib.sha256((prev_hash + _canonical(row)).encode()).hexdigest()


def _layout(per_tenant: bool) -> Callable[[Any], str | None]:
    """Which chain a row belongs to: its tenant's, or the one global chain."""
    return (lambda row: row.tenant_id) if per_tenant else (lambda row: None)


def _first_break(rows: Sequence[Any], chain_of: Callable[[Any], str | None]) -> int | None:
    """The id of the first row that does not verify in this layout, or None when every chain is intact."""
    prev: dict[str | None, str] = {}
    for row in rows:
        expected = prev.get(chain_of(row), GENESIS)
        if row.prev_hash != expected or _digest(expected, row) != row.hash:
            return int(row.id)
        prev[chain_of(row)] = row.hash
    return None


def _rechain(*, per_tenant: bool) -> int:
    """Re-chain the audit log per tenant (or globally). Returns the number of rows rewritten."""
    bind = op.get_bind()
    rows = bind.execute(
        text(
            "SELECT id, tenant_id, at, actor, action, target, node_path::text AS node_path, channel, details, "
            "prev_hash, hash FROM audit_log ORDER BY id"
        )
    ).all()
    chain_of = _layout(per_tenant)
    prev: dict[str | None, str] = {}
    changes: list[dict[str, Any]] = []
    for row in rows:
        p = prev.get(chain_of(row), GENESIS)
        h = _digest(p, row)
        if (p, h) != (row.prev_hash, row.hash):
            changes.append({"id": row.id, "prev": p, "hash": h})
        prev[chain_of(row)] = h
    if not changes:
        return 0
    # The chain as it is now (the other layout) must be intact: a migration never launders tampering.
    broken = _first_break(rows, _layout(not per_tenant))
    if broken is not None:
        raise RuntimeError(
            f"audit_log hash chain is broken at row {broken}; refusing to re-chain it. "
            "Investigate (python -m tempa_api.audit verify) before migrating."
        )
    bind.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_update_delete"))
    # Two passes, so no intermediate state collides with the unique index on hash.
    bind.execute(
        text("UPDATE audit_log SET hash = 'rechain-' || id WHERE id = ANY(:ids)"),
        {"ids": [c["id"] for c in changes]},
    )
    bind.execute(text("UPDATE audit_log SET prev_hash = :prev, hash = :hash WHERE id = :id"), changes)
    bind.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_update_delete"))
    return len(changes)


# --- migration --------------------------------------------------------------------------------------------


def upgrade() -> None:
    # The head of a tenant's chain: the last row of that tenant.
    op.execute("CREATE INDEX IF NOT EXISTS ix_audit_log_tenant_chain ON audit_log (tenant_id, id)")
    _rechain(per_tenant=True)
    for table in [*DIRECT, *THROUGH_PARENT]:
        condition = _condition(table)
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({condition}) WITH CHECK ({condition})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in [*THROUGH_PARENT, *DIRECT]:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
    _rechain(per_tenant=False)
    op.execute("DROP INDEX IF EXISTS ix_audit_log_tenant_chain")
