"""Migration 0017 (TEMPA-078) on seeded data: the config store tables, source-agnostic config versions, the
previous release's inserts during the rollout, and the downgrade.

Runs the real migrations as the owner role between the previous revision and head, so it does not use the `db`
fixture (whose open session would block the DDL).
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import alembic_config
from tests.test_migration_0005 import truncate

REVISION = "0017"
OVERLAY_KEY = "good2+0f0f0f0f0f0f"
LIVE, OLD = uuid.uuid4(), uuid.uuid4()


def policies(admin: Engine, table: str) -> tuple[bool, bool, list[str]] | None:
    with admin.connect() as conn:
        row = conn.execute(
            text(
                "SELECT c.relrowsecurity, c.relforcerowsecurity, "
                "array(SELECT polname::text FROM pg_policy WHERE polrelid = c.oid) "
                "FROM pg_class c WHERE c.relname = :t"
            ),
            {"t": table},
        ).one_or_none()
    return (row[0], row[1], list(row[2])) if row else None


def versions(admin: Engine) -> dict[str, dict[str, Any]]:
    with admin.connect() as conn:
        rows = conn.execute(text("SELECT * FROM config_versions")).mappings().all()
    return {str(r["git_sha"] or r["source_ref"]): dict(r) for r in rows}


@pytest.fixture
def before(database_url: str, engine: Engine) -> Iterator[str]:
    """The schema just before 0017 with two tenants, a live overlay version and a superseded one; back at
    head afterwards."""
    truncate(engine)
    cfg = alembic_config(database_url)
    previous = ScriptDirectory.from_config(cfg).get_revision(REVISION).down_revision
    assert isinstance(previous, str)
    command.downgrade(cfg, previous)
    with engine.begin() as conn:  # the superuser: seeding is not what this test is about
        for tenant in ("devleaps", "acme"):
            conn.execute(
                text("INSERT INTO tenants (id, name, settings) VALUES (:t, :n, '{}')"),
                {"t": tenant, "n": tenant},
            )
        for vid, sha, status in ((OLD, "good1", "superseded"), (LIVE, OVERLAY_KEY, "live")):
            conn.execute(
                text(
                    "INSERT INTO config_versions (id, tenant_id, git_sha, status, errors, snapshot) "
                    "VALUES (:id, 'devleaps', :sha, :status, '[]', '{\"tenant\": {}}')"
                ),
                {"id": vid, "sha": sha, "status": status},
            )
        conn.execute(
            text("UPDATE tenants SET live_config_version_id = :id WHERE id = 'devleaps'"), {"id": LIVE}
        )
    yield previous
    truncate(engine)
    command.upgrade(cfg, "head")


def test_upgrade_on_seeded_data_and_downgrade(before: str, database_url: str, engine: Engine) -> None:
    cfg = alembic_config(database_url)
    command.upgrade(cfg, REVISION)
    for table in ("config_blobs", "config_bundles"):
        assert policies(engine, table) == (True, True, ["tenant_isolation"])

    # Existing versions are GitHub versions named by their git key, without a bundle.
    rows = versions(engine)
    assert {k: (r["source"], r["source_ref"], r["bundle_id"], r["created_by"]) for k, r in rows.items()} == {
        "good1": ("github", "good1", None, None),
        OVERLAY_KEY: ("github", OVERLAY_KEY, None, None),
    }
    with engine.begin() as conn:
        assert (
            conn.execute(text("SELECT live_config_version_id FROM tenants WHERE id = 'devleaps'")).scalar()
            == LIVE
        )
        # The previous release, still serving during the rollout, inserts git_sha only.
        conn.execute(
            text(
                "INSERT INTO config_versions (id, tenant_id, git_sha, status, errors) "
                "VALUES (:id, 'acme', 'acme1', 'invalid', '[]')"
            ),
            {"id": uuid.uuid4()},
        )
        # The new release: a version from another source, with a bundle in the store.
        conn.execute(
            text(
                "INSERT INTO config_bundles (tenant_id, id, manifest, file_count, total_size) "
                "VALUES ('devleaps', 'sha256:b', '{}', 0, 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO config_versions (id, tenant_id, source, source_ref, bundle_id, status, errors) "
                "VALUES (:id, 'devleaps', 'upload', 'upload-1', 'sha256:b', 'valid', '[]')"
            ),
            {"id": uuid.uuid4()},
        )
    rows = versions(engine)
    assert (rows["acme1"]["source"], rows["acme1"]["source_ref"]) == ("github", "acme1")
    assert (rows["upload-1"]["git_sha"], rows["upload-1"]["bundle_id"]) == (None, "sha256:b")

    refused = [
        # A GitHub version needs its git sha; a source is one of the known ones; a ref is unique per source.
        "INSERT INTO config_versions (id, tenant_id, source, source_ref, status, errors) "
        "VALUES (gen_random_uuid(), 'devleaps', 'github', 'x', 'valid', '[]')",
        "INSERT INTO config_versions (id, tenant_id, source, source_ref, status, errors) "
        "VALUES (gen_random_uuid(), 'devleaps', 'ftp', 'x', 'valid', '[]')",
        "INSERT INTO config_versions (id, tenant_id, source, source_ref, status, errors) "
        "VALUES (gen_random_uuid(), 'devleaps', 'upload', 'upload-1', 'valid', '[]')",
        # A bundle of another tenant is not this version's.
        "INSERT INTO config_versions (id, tenant_id, source, source_ref, bundle_id, status, errors) "
        "VALUES (gen_random_uuid(), 'acme', 'upload', 'u9', 'sha256:b', 'valid', '[]')",
    ]
    for statement in refused:
        with pytest.raises(DBAPIError), engine.begin() as conn:
            conn.execute(text(statement))

    command.downgrade(cfg, before)
    assert not {"config_blobs", "config_bundles"} & set(inspect(engine).get_table_names())
    columns = {c["name"]: c for c in inspect(engine).get_columns("config_versions")}
    assert not {"source", "source_ref", "bundle_id", "created_by"} & set(columns)
    assert columns["git_sha"]["nullable"] is False
    # The upload keeps its row (and snapshot) under its ref; the live version is untouched.
    assert set(versions(engine)) == {"good1", OVERLAY_KEY, "acme1", "upload-1"}
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT live_config_version_id FROM tenants WHERE id = 'devleaps'")).scalar()
            == LIVE
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'config_versions_source_ref'")
            ).scalar()
            == 0
        )

    # Up again, idempotently.
    command.upgrade(cfg, REVISION)
    assert versions(engine)["upload-1"]["source"] == "github"  # the downgrade made it a git-named version
