"""accounts and identities independent of Entra, users linked to an account

Revision ID: 0007
Revises: 0005
Create Date: 2026-11-01

TEMPA-060. A person is an account (global) with identities (provider + subject); a user stays the person's
membership in one tenant and now points at its account.

- `accounts` and `identities` have no tenant column. Row-level security (forced, like every table):
  - `identities`: the system context only (`system_only`). Under a tenant nothing is visible and nothing can be
    written: identities link one person's logins across tenants, and only sign-in needs them.
  - `accounts`: the system context for everything (`system_only`), plus read-only for a tenant on the accounts
    of its own users (`tenant_members_read`, an EXISTS on `users`, which RLS filters to the tenant in turn).
- `users.account_id` is added nullable, backfilled here, and stays nullable for one release: the previous
  release, still running during a rolling deploy, creates users without it, and sign-in adopts those. A later
  migration makes it NOT NULL and drops `users.subject` (two-release drops).

Backfill (env.py runs migrations in the system context, so it sees every tenant's users): one account per
person, one identity per legacy subject:

- `demo:<id>` → identity `demo` / `<id>`; `devtools:<email>` → identity `devtools` / `<email>`;
- anything else is an Entra oid → identity `entra` / `<directory>/<oid>` when the user's tenant has exactly one
  Entra directory: the installation's own (`TEMPA_ENTRA_TENANT_ID`) for the home tenant (`TEMPA_TENANT_ID`),
  plus those listed in the tenant's settings (`entra_tenant_ids`). With none or several the directory is
  unknown: the user gets an account without an identity, and its first sign-in attaches one (it finds the user
  by its legacy subject, exactly as before).
- Users with the same identity (one person in two tenants) share one account. Backfilled e-mails are not
  verified: they never link accounts.

Idempotent: tables and columns are created if missing, policies are dropped and recreated, the backfill only
touches users without an account. Downgrade drops the column and both tables (the accounts are derived data).
"""

import os
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

revision: str = "0007"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "current_setting('tempa.system', true) = 'on'"
TENANT_MEMBERS = "EXISTS (SELECT 1 FROM users u WHERE u.account_id = accounts.id)"
ENTRA_DIRECTORIES = "entra_tenant_ids"


def _directories(tenant_id: str, settings: Any, home_tenant: str, home_directory: str) -> set[str]:
    """The Entra directories whose sign-ins belong to a tenant (a frozen copy of tempa_api.tenancy's rule)."""
    found: set[str] = set()
    claimed = settings.get(ENTRA_DIRECTORIES) if isinstance(settings, dict) else None
    if isinstance(claimed, list):
        found |= {d.strip().lower() for d in claimed if isinstance(d, str) and d.strip()}
    if home_directory and tenant_id == home_tenant:
        found.add(home_directory.strip().lower())
    return found


def identity_for(subject: str, directory: str | None) -> tuple[str, str] | None:
    """(provider, subject) of a legacy user subject, or None when it cannot be known."""
    for provider in ("demo", "devtools"):
        if subject.startswith(f"{provider}:"):
            return provider, subject.removeprefix(f"{provider}:")
    return ("entra", f"{directory}/{subject}") if directory else None


def _backfill() -> None:
    bind = op.get_bind()
    home_tenant = os.environ.get("TEMPA_TENANT_ID") or "devleaps"
    home_directory = os.environ.get("TEMPA_ENTRA_TENANT_ID") or ""
    tenants = {
        row.id: _directories(row.id, row.settings, home_tenant, home_directory)
        for row in bind.execute(text("SELECT id, settings FROM tenants"))
    }
    users = bind.execute(
        text(
            "SELECT id, tenant_id, subject, email, name, created_at FROM users "
            "WHERE account_id IS NULL ORDER BY created_at, id"
        )
    ).all()
    accounts: dict[tuple[str, str], uuid.UUID] = {
        (row.provider, row.subject): row.account_id
        for row in bind.execute(text("SELECT provider, subject, account_id FROM identities"))
    }
    for user in users:
        directories = tenants.get(user.tenant_id, set())
        directory = next(iter(directories)) if len(directories) == 1 else None
        key = identity_for(user.subject, directory)
        account_id = accounts.get(key) if key else None
        if account_id is None:
            account_id = uuid.uuid4()
            bind.execute(
                text("INSERT INTO accounts (id, email, name, created_at) VALUES (:id, :email, :name, :at)"),
                {"id": account_id, "email": user.email.lower(), "name": user.name, "at": user.created_at},
            )
            if key:
                bind.execute(
                    text(
                        "INSERT INTO identities (id, account_id, provider, subject, email, email_verified, "
                        "created_at) VALUES (:id, :account, :provider, :subject, :email, false, :at)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "account": account_id,
                        "provider": key[0],
                        "subject": key[1],
                        "email": user.email.lower(),
                        "at": user.created_at,
                    },
                )
                accounts[key] = account_id
        bind.execute(
            text("UPDATE users SET account_id = :account WHERE id = :id"),
            {"account": account_id, "id": user.id},
        )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "accounts" not in tables:
        op.create_table(
            "accounts",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("email", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.PrimaryKeyConstraint("id"),
        )
    if "identities" not in tables:
        op.create_table(
            "identities",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("account_id", sa.Uuid(), nullable=False),
            sa.Column("provider", sa.String(length=32), nullable=False),
            sa.Column("subject", sa.Text(), nullable=False),
            sa.Column("email", sa.Text(), nullable=True),
            sa.Column("email_verified", sa.Boolean(), nullable=False),
            sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
            sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("provider", "subject"),
        )
        op.create_index("ix_identities_account_id", "identities", ["account_id"])
    if "account_id" not in {c["name"] for c in inspector.get_columns("users")}:
        op.add_column("users", sa.Column("account_id", sa.Uuid(), nullable=True))
        op.create_foreign_key("users_account_id_fkey", "users", "accounts", ["account_id"], ["id"])
        op.create_unique_constraint("users_tenant_id_account_id_key", "users", ["tenant_id", "account_id"])
        op.create_index("ix_users_account_id", "users", ["account_id"])

    for table in ("accounts", "identities"):
        op.execute(f"DROP POLICY IF EXISTS system_only ON {table}")
        op.execute(f"CREATE POLICY system_only ON {table} FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS tenant_members_read ON accounts")
    op.execute(f"CREATE POLICY tenant_members_read ON accounts FOR SELECT USING ({TENANT_MEMBERS})")

    _backfill()


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_members_read ON accounts")  # it reads users.account_id
    op.drop_index("ix_users_account_id", table_name="users")
    op.drop_constraint("users_tenant_id_account_id_key", "users", type_="unique")
    op.drop_constraint("users_account_id_fkey", "users", type_="foreignkey")
    op.drop_column("users", "account_id")
    op.drop_index("ix_identities_account_id", table_name="identities")
    op.drop_table("identities")
    op.drop_table("accounts")
