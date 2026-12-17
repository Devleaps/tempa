"""tempa-admin (TEMPA-335): every command, through `main` where it runs as a person would run it. The database
commands run against the test database or a scratch one (real Postgres); pg_dump and pg_restore are faked."""

import io
import json
import os
import stat
import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tempa_api import admin
from tempa_api.admin import AdminError
from tempa_api.admin.__main__ import main
from tempa_api.config import Settings
from tempa_api.db.models import ConfigSyncRun, ConfigVersion, Invitation, Node, Tenant
from tempa_api.db.rls import bind_tenant
from tempa_api.profile.signing import SigningKey
from tempa_api.restore import drill
from tempa_api.secret_store import parse_kek
from tests.conftest import TEST_DATABASE_URL

SECRET_VALUES = {
    "token_secret": "not-a-real-token-secret-0123456789abcdef",
    "clickhouse_password": "not-a-real-clickhouse-password",
    "smtp_password": "not-a-real-smtp-password",
}


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture
def env_settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """The commands read the settings from the environment: here, the test's own."""
    monkeypatch.setattr("tempa_api.admin.__main__.get_settings", lambda: settings)
    return settings


# --- init-secrets ----------------------------------------------------------------------------------------


def test_init_secrets_prints_every_secret_in_the_form_tempa_api_accepts() -> None:
    code, out = run("init-secrets")
    assert code == 0
    values = dict(line.split("=", 1) for line in out.splitlines() if line and not line.startswith("#"))
    assert set(values) == {
        "TEMPA_TOKEN_SECRET",
        "TEMPA_SIGNING_KEY_ID",
        "TEMPA_SIGNING_PRIVATE_KEY",
        "TEMPA_TELEMETRY_TOKEN_SECRET",
        "TEMPA_TELEMETRY_PSEUDONYM_SECRET",
        "TEMPA_OTEL_COLLECTOR_TOKEN",
        "TEMPA_WEB_SESSION_SECRET",
        "TEMPA_SECRETS_KEK",
    }
    SigningKey.from_seed(values["TEMPA_SIGNING_KEY_ID"], values["TEMPA_SIGNING_PRIVATE_KEY"])
    assert len(parse_kek(values["TEMPA_SECRETS_KEK"], "TEMPA_SECRETS_KEK")) == 32
    Settings(token_secret=values["TEMPA_TOKEN_SECRET"], secrets_kek=SecretStr(values["TEMPA_SECRETS_KEK"]))
    assert len(values["TEMPA_WEB_SESSION_SECRET"]) >= 32
    assert run("init-secrets")[1] != out  # fresh every time


def test_init_secrets_writes_a_private_file_and_never_overwrites_one(tmp_path: Path) -> None:
    target = tmp_path / "tempa.secrets.json"
    assert run("init-secrets", "--format", "json", "--out", str(target))[0] == 0
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600
    assert set(json.loads(target.read_text())) >= {"TEMPA_TOKEN_SECRET", "TEMPA_SECRETS_KEK"}
    before = target.read_text()
    assert run("init-secrets", "--out", str(target))[0] == 2
    assert target.read_text() == before


# --- migrate and upgrade-check ---------------------------------------------------------------------------


@pytest.fixture
def scratch() -> Any:
    if not TEST_DATABASE_URL:
        pytest.skip("TEMPA_TEST_DATABASE_URL is not set")
    with drill.scratch_database(drill.local_url(TEST_DATABASE_URL)) as url:
        yield Settings(database_url=url.render_as_string(hide_password=False))


def test_migrate_brings_an_empty_database_to_this_image(
    scratch: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempa_api.admin.__main__.get_settings", lambda: scratch)
    before = admin.upgrade_check(scratch)["database"]
    assert (
        before["current"] == [] and len(before["pending"]) > 50 and before["pending"][-1] in before["heads"]
    )
    code, out = run("migrate")
    assert code == 0, out
    after = admin.upgrade_check(scratch)["database"]
    assert after["current"] == after["heads"] and after["pending"] == []


def test_upgrade_check_reports_version_migrations_and_modules(env_settings: Settings) -> None:
    code, out = run("upgrade-check")
    report = json.loads(out)
    assert code == 0 and report["version"] == env_settings.version
    assert report["database"]["pending"] == [] and report["database"]["unknown"] == []
    assert isinstance(report["modules"], list) and report["module_api"]


def test_upgrade_check_fails_without_a_database() -> None:
    settings = Settings(database_url="postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    assert admin.upgrade_check(settings)["database"] == {"reachable": False}


# --- bootstrap-owner -------------------------------------------------------------------------------------


def test_bootstrap_owner_creates_the_home_tenant_and_invites_its_owner(
    env_settings: Settings, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = f"zz-admin-{uuid.uuid4().hex[:6]}"
    env_settings.tenant_id = tenant
    code, out = run("bootstrap-owner", "Owner@Example.com", "--name", "Example Corp")
    assert code == 0, out
    assert "platform_owner" in out and "/invite/" in out  # no mail transport: the link to share
    db.expire_all()
    row = db.get(Tenant, tenant)
    assert row is not None and row.name == "Example Corp" and row.status == "active"
    bind_tenant(db, tenant)
    invite = db.scalar(select(Invitation).where(Invitation.tenant_id == tenant))
    assert invite is not None and invite.role == "platform_owner" and invite.email == "owner@example.com"
    root = db.get(Node, invite.node_id)
    assert root is not None and root.key == tenant


def test_bootstrap_owner_gives_a_tenant_without_a_config_its_node(
    settings: Settings, owner_engine: Engine, db: Session
) -> None:
    tenant = f"zz-admin-{uuid.uuid4().hex[:6]}"
    db.add(Tenant(id=tenant, name=tenant, settings={}))  # as a first sign-in leaves it
    db.commit()
    with Session(owner_engine, expire_on_commit=False) as session:
        invited = admin.bootstrap_owner(session, settings, "owner@example.com", tenant)
    assert invited.accept_url and invited.invitation.tenant_id == tenant


def test_bootstrap_owner_refuses_a_non_address(env_settings: Settings) -> None:
    assert run("bootstrap-owner", "not-an-address")[0] == 2


# --- backup and restore ----------------------------------------------------------------------------------


def test_backup_without_pg_dump_prints_the_command_without_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempa_api.admin.shutil.which", lambda name: None)
    settings = Settings(
        database_url="postgresql+psycopg://tempa:not-a-real-db-password@db.example:5432/tempa"
    )
    result = admin.backup(settings, tmp_path)
    assert result.dump is None and "not-a-real-db-password" not in "".join(result.commands)
    assert "pg_dump -Fc" in result.commands[0] and "<password>" in result.commands[0]
    assert result.manifest["database"] == "tempa"


def test_backup_runs_pg_dump_with_the_password_in_the_environment_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempa_api.admin.shutil.which", lambda name: f"/usr/bin/{name}")
    seen: dict[str, Any] = {}

    def fake_pg_dump(argv: list[str], *, env: dict[str, str], check: bool) -> None:
        seen.update(argv=argv, env=env)
        Path(argv[argv.index("-f") + 1]).write_bytes(b"PGDMP fictional")

    url = "postgresql+psycopg://tempa:not-a-real-db-password@db.example:5432/tempa?sslmode=require"
    result = admin.backup(Settings(database_url=url), tmp_path, run=fake_pg_dump)
    assert result.dump is not None and result.dump.exists()
    assert "not-a-real-db-password" not in " ".join(seen["argv"])
    assert seen["env"]["PGPASSWORD"] == "not-a-real-db-password" and seen["env"]["PGSSLMODE"] == "require"
    manifest = json.loads(Path(f"{result.dump}.json").read_text())
    assert manifest["file"] == result.dump.name and len(manifest["sha256"]) == 64


def test_restore_needs_the_database_name_and_runs_pg_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "tempa.dump"
    dump.write_bytes(b"PGDMP fictional")
    settings = Settings(database_url="postgresql+psycopg://tempa:not-a-real-db-password@db.example/tempa_new")
    with pytest.raises(AdminError, match="tempa_new"):
        admin.restore(settings, dump, "tempa")
    with pytest.raises(AdminError, match="no backup file"):
        admin.restore(settings, tmp_path / "missing.dump", "tempa_new")
    monkeypatch.setattr("tempa_api.admin.shutil.which", lambda name: f"/usr/bin/{name}")
    seen: list[list[str]] = []
    steps = admin.restore(settings, dump, "tempa_new", run=lambda argv, **kwargs: seen.append(argv))
    assert seen[0][:4] == ["/usr/bin/pg_restore", "--clean", "--if-exists", "--no-owner"]
    assert steps[0] == "tempa-admin migrate"
    monkeypatch.setattr("tempa_api.admin.shutil.which", lambda name: None)
    assert "pg_restore" in admin.restore(settings, dump, "tempa_new")[0]


# --- support-bundle --------------------------------------------------------------------------------------


def test_redaction_keeps_no_secret_address_or_credential() -> None:
    assert admin.redact("token_secret", "x" * 40) == "<set>"
    assert admin.redact("clickhouse_password", None) == "<unset>"
    assert admin.redact("mcp_credentials", {"s": {"Authorization": SecretStr("Bearer x")}}) == "<set>"
    assert admin.redact("database_url", "postgresql+psycopg://u:pw@db.example:5432/t?sslmode=require") == (
        "postgresql+psycopg://<redacted>@db.example:5432/t"
    )
    assert admin.redact("operators", ["ops@example.com", "b@example.com"]) == "<2 redacted>"
    assert admin.redact("mail_from", "Tempa <no-reply@example.com>") == "<redacted>"
    assert admin.redact("signing_key_id", "tempa-2026-12") == "tempa-2026-12"
    assert admin.redact("production_hosts", ["tempa.example"]) == ["tempa.example"]


def test_the_support_bundle_has_health_and_error_counts_and_no_secret(
    env_settings: Settings, db: Session, tmp_path: Path, published: ConfigVersion
) -> None:
    for name, value in SECRET_VALUES.items():
        setattr(env_settings, name, SecretStr(value) if name != "token_secret" else value)
    env_settings.operators = ["ops@example.com"]
    db.add(
        ConfigSyncRun(
            tenant_id="devleaps",
            trigger="catch_up",
            outcome="error",
            error="clone of owner@example.com failed",
        )
    )
    db.commit()
    target = tmp_path / "bundle.json"
    assert run("support-bundle", "--out", str(target))[0] == 0
    text = target.read_text()
    for value in (*SECRET_VALUES.values(), "ops@example.com", "owner@example.com"):
        assert value not in text
    bundle = json.loads(text)
    assert bundle["settings"]["token_secret"] == "<set>" and bundle["settings"]["operators"] == "<1 redacted>"
    syncs = {row["tenant"]: row["count"] for row in bundle["recent_errors"]["config_sync"]}
    assert syncs.get("devleaps", 0) >= 1
    assert {c["name"] for c in bundle["doctor"]} >= {"database", "row-level security", "migrations"}


# --- doctor ----------------------------------------------------------------------------------------------


def test_doctor_checks_the_database_and_names_what_is_missing(env_settings: Settings) -> None:
    code, out = run("doctor", "--offline")
    assert code == 1 and out.startswith("ok    database")  # the test settings have no token secret
    status = {c.name: c.status for c in admin.doctor(env_settings, network=False)}
    assert status["database"] == "ok" and status["migrations"] == "ok"
    assert status["row-level security"] == "ok" and status["database role"] == "ok"
    assert status["TEMPA_TOKEN_SECRET"] == "fail"
    assert status["mail"] == "warn" and status["logins"] == "ok"


def test_doctor_passes_with_the_secrets_set(env_settings: Settings) -> None:
    values = admin.new_secrets()
    env_settings.token_secret = values["TEMPA_TOKEN_SECRET"]
    env_settings.signing_private_key = values["TEMPA_SIGNING_PRIVATE_KEY"]
    env_settings.telemetry_token_secret = SecretStr(values["TEMPA_TELEMETRY_TOKEN_SECRET"])
    env_settings.telemetry_pseudonym_secret = SecretStr(values["TEMPA_TELEMETRY_PSEUDONYM_SECRET"])
    env_settings.secrets_kek = SecretStr(values["TEMPA_SECRETS_KEK"])
    checks = admin.doctor(env_settings, network=False)
    assert [c.name for c in checks if c.status == "fail"] == []


def test_doctor_fails_without_a_database() -> None:
    checks = admin.doctor(
        Settings(database_url="postgresql+psycopg://nobody:x@127.0.0.1:1/none"), network=False
    )
    assert checks[0].name == "database" and checks[0].status == "fail"


def test_the_console_script_is_declared() -> None:
    pyproject = (Path(admin.__file__).parents[2] / "pyproject.toml").read_text()
    assert 'tempa-admin = "tempa_api.admin.__main__:main"' in pyproject
