"""config versions from any Git URL: source `git`

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-01

TEMPA-079. A config version's `source` may be `git` (a config source of kind `git`, read with the system git
from any URL; `source_ref` is the commit sha, `git_sha` stays empty: that column is the GitHub version key).
Only the check constraint changes. Expand-only: the previous release never writes `git`.

Downgrade: `git` versions become `import` versions (the previous release's nearest source: a tree brought in
from elsewhere), keeping their rows, bundles and snapshots, so a live `git` version stays live. Idempotent.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = ("github", "upload", "ui", "mcp", "import")
AFTER = ("github", "git", "upload", "ui", "mcp", "import")


def _check(sources: Sequence[str]) -> None:
    op.execute("ALTER TABLE config_versions DROP CONSTRAINT IF EXISTS config_version_source")
    op.create_check_constraint(
        "config_version_source", "config_versions", f"source IN ({', '.join(repr(s) for s in sources)})"
    )


def upgrade() -> None:
    _check(AFTER)


def downgrade() -> None:
    op.execute("UPDATE config_versions SET source = 'import' WHERE source = 'git'")
    _check(BEFORE)
