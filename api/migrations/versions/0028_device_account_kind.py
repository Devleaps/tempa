"""devices: the Claude account kind of the last session and the training attestation

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-01

TEMPA-132. The heartbeat reports which kind of Claude account the device's last Claude Code session used
(`account_kind`: api_key, cloud, team_or_enterprise, personal or unknown; never which account), what the CLI
based that on (`account_signal`), and the developer's attestation that model training is off
(`training_attested_at`, `training_attested_cli`). For the fleet view and the `account_kinds` KPI.

Nullable: a device whose CLI predates this revision reports none. Covered by the table's row-level security
policy (0005). Idempotent. Downgrade drops the columns.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = {
    "account_kind": "VARCHAR(32)",
    "account_signal": "VARCHAR(32)",
    "training_attested_at": "TIMESTAMP WITH TIME ZONE",
    "training_attested_cli": "VARCHAR(32)",
}


def upgrade() -> None:
    for name, kind in COLUMNS.items():
        op.execute(f"ALTER TABLE devices ADD COLUMN IF NOT EXISTS {name} {kind}")


def downgrade() -> None:
    for name in COLUMNS:
        op.execute(f"ALTER TABLE devices DROP COLUMN IF EXISTS {name}")
