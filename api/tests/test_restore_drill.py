"""The restore drill (TEMPA-130): local Postgres only, and it passes end to end on a scratch database."""

import pytest
from sqlalchemy import Engine, text

from tempa_api.restore import drill
from tempa_api.restore.__main__ import main
from tests.conftest import TEST_DATABASE_URL


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://tempa:x@db.example.com:5432/tempa",
        "postgresql+psycopg://tempa:x@10.0.0.12/tempa",
        "postgresql+psycopg://tempa:x@postgres/tempa",
        "postgresql+psycopg://tempa:x@/tempa?host=/var/run/postgresql",
        "sqlite:///drill.db",
    ],
    ids=["managed", "private-ip", "compose-service", "socket", "not-postgres"],
)
def test_the_drill_refuses_anything_but_local_postgres(url: str) -> None:
    with pytest.raises(drill.NotLocal):
        drill.local_url(url)
    assert main(["drill", "--database-url", url]) == 2


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_local_servers_are_accepted(host: str) -> None:
    assert drill.local_url(f"postgresql+psycopg://tempa:x@{host}:55441/postgres").port == 55441


def test_the_drill_restores_a_tenant_and_cleans_up(admin_engine: Engine) -> None:
    assert TEST_DATABASE_URL is not None
    report = drill.run(TEST_DATABASE_URL, log=lambda line: None)
    assert report.ok, [(s.name, s.note) for s in report.steps if not s.ok]
    assert [s.name for s in report.steps] == [
        "migrate",
        "row-level security",
        "seed",
        "count",
        "export",
        "delete",
        "restore",
        "verify",
    ]
    assert report.restored is not None and report.restored.rows["users"] == 1
    assert report.restore_seconds > 0
    log = drill.markdown(report)
    assert "Result: **PASS**" in log and "| restore |" in log and "refresh_tokens" in log
    with admin_engine.connect() as conn:
        left = conn.execute(text("SELECT datname FROM pg_database WHERE datname LIKE 'tempa_drill_%'")).all()
        roles = conn.execute(text("SELECT rolname FROM pg_roles WHERE rolname LIKE 'tempa_drill_%'")).all()
    assert left == [] and roles == []
