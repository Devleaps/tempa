"""Tests for scripts/check-migrations.py (TEMPA-340).

uvx --from pytest==9.1.1 pytest -q scripts/test_check_migrations.py
"""

import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("check_migrations", Path(__file__).with_name("check-migrations.py"))
assert _spec and _spec.loader
check_migrations = importlib.util.module_from_spec(_spec)
sys.modules["check_migrations"] = check_migrations
_spec.loader.exec_module(check_migrations)


def migration(upgrade: str, downgrade: str = "    pass") -> str:
    return (
        '"""a migration"""\n\nimport sqlalchemy as sa\nfrom alembic import op\n\n\n'
        f"def upgrade() -> None:\n{upgrade}\n\n\ndef downgrade() -> None:\n{downgrade}\n"
    )


def findings(source: str) -> list[str]:
    return [f.what for f in check_migrations.check_source(source, "0099_x.py")]


@pytest.mark.parametrize(
    ("body", "what"),
    [
        ('    op.drop_column("users", "nickname")', "drop_column"),
        ('    op.drop_table("legacy")', "drop_table"),
        ('    op.rename_table("old", "new")', "rename_table"),
        ('    op.alter_column("users", "nick", new_column_name="nickname")', "alter_column(new_column_name=...)"),
        (
            '    with op.batch_alter_table("users") as batch:\n        batch.drop_column("nickname")',
            "drop_column",
        ),
        ('    op.execute("ALTER TABLE users DROP COLUMN nickname")', "execute(DROP COLUMN ...)"),
        ('    op.execute(sa.text("DROP TABLE IF EXISTS legacy"))', "execute(DROP TABLE ...)"),
        ('    op.execute("ALTER TABLE users RENAME COLUMN nick TO nickname")', "execute(RENAME COLUMN ...)"),
        ('    op.execute("ALTER TABLE old RENAME TO new")', "execute(RENAME TO ...)"),
    ],
)
def test_a_destructive_operation_without_a_marker_is_flagged(body: str, what: str) -> None:
    assert findings(migration(body)) == [what]


def test_a_marker_on_the_line_above_allows_it() -> None:
    body = (
        '    # contract: safe because v0.48.0 stopped reading users.nickname\n    op.drop_column("users", "nickname")'
    )
    assert findings(migration(body)) == []


def test_a_marker_on_the_same_line_allows_it() -> None:
    body = '    op.drop_table("legacy")  # contract: safe because nothing reads it since v0.40.0'
    assert findings(migration(body)) == []


def test_a_marker_above_a_block_of_comments_allows_it() -> None:
    body = (
        "    # contract: safe because v0.48.0 stopped reading it\n"
        "    # (the expand step was 0060)\n"
        '    op.drop_column("users", "nickname")'
    )
    assert findings(migration(body)) == []


def test_a_marker_without_a_reason_does_not_count() -> None:
    body = '    op.drop_column("users", "nickname")  # contract: safe because'
    assert findings(migration(body)) == ["drop_column"]


def test_a_marker_for_another_operation_does_not_count() -> None:
    body = (
        '    op.drop_column("users", "a")  # contract: safe because unused since v0.40.0\n'
        '    op.drop_column("users", "b")'
    )
    assert findings(migration(body)) == ["drop_column"]


def test_downgrade_is_not_checked() -> None:
    source = migration(
        '    op.add_column("users", sa.Column("nickname", sa.Text()))', '    op.drop_column("users", "nickname")'
    )
    assert findings(source) == []


def test_additive_changes_pass() -> None:
    body = (
        '    op.add_column("users", sa.Column("nickname", sa.Text()))\n'
        '    op.create_table("new", sa.Column("id", sa.Integer(), primary_key=True))\n'
        '    op.alter_column("users", "nickname", nullable=True)\n'
        '    op.execute("CREATE INDEX IF NOT EXISTS ix ON users (nickname)")'
    )
    assert findings(migration(body)) == []


def test_main_fails_on_a_finding(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "0099_bad.py"
    bad.write_text(migration('    op.drop_table("legacy")'), encoding="utf-8")
    good = tmp_path / "0100_good.py"
    good.write_text(migration('    op.add_column("t", sa.Column("c", sa.Text()))'), encoding="utf-8")
    assert check_migrations.main([str(bad), str(good)]) == 1
    out = capsys.readouterr().out
    assert "0099_bad.py:8: drop_table" in out
    assert check_migrations.main([str(good)]) == 0
