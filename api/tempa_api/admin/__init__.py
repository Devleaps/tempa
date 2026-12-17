"""tempa-admin (TEMPA-335): the routine work of running a Tempa installation, in the API image.

    tempa-admin init-secrets [--out FILE] [--format env|json]
    tempa-admin migrate
    tempa-admin bootstrap-owner <email> [--tenant ID] [--name NAME]
    tempa-admin backup [--out DIR]
    tempa-admin restore <dump> --confirm <database>
    tempa-admin upgrade-check
    tempa-admin support-bundle [--out FILE]
    tempa-admin doctor
    tempa-admin status-report [--dry-run]

The same as `python -m tempa_api.admin ...`. Every command reads the installation's settings from the
environment (`TEMPA_*`), like tempa-api itself; docs/operations.md "tempa-admin" has the details. The logic is
here, the argument parsing in `__main__.py`.
"""

import base64
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import SecretStr
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tempa_api import __version__
from tempa_api.auth.generic_oidc import from_settings as oidc_from_settings
from tempa_api.auth.provider_http import ProviderError
from tempa_api.config import Settings
from tempa_api.db.models import AuditForwarding, ConfigSyncRun, Node, NotificationDelivery, Tenant
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.mail import transport_for
from tempa_api.modules import API_VERSION, ModuleError
from tempa_api.modules.loader import discover
from tempa_api.profile.signing import SigningKey
from tempa_api.routes.health import db_role, rls_mode
from tempa_api.secret_store import kek_provider, parse_kek
from tempa_api.services import lifecycle
from tempa_api.services.memberships import Invited
from tempa_api.services.tree import ltree_path
from tempa_api.telemetry_store import stores
from tempa_api.tenancy import home_tenant

API_DIR = Path(__file__).resolve().parents[2]
"""Where alembic.ini and migrations/ are: the api/ folder, /app in the image."""
MIGRATIONS = API_DIR / "migrations"
REDACTED = "<redacted>"
SENSITIVE = re.compile(r"secret|token|password|private|kek|credential|_key$|api_key", re.IGNORECASE)
"""Setting names whose values never leave the installation: only whether they are set."""
NOT_SENSITIVE = frozenset({"signing_key_id", "signing_public_keys", "signing_key_endorsements"})
"""Public keys and their id: safe to show."""
TIMEOUT = 5.0
ERROR_WINDOW = timedelta(days=7)


class AdminError(Exception):
    """A command that cannot do what it was asked; the message says why (exit code 2)."""


# --- init-secrets ----------------------------------------------------------------------------------------


def _random_b64(size: int) -> str:
    return base64.b64encode(secrets.token_bytes(size)).decode()


def new_secrets(now: datetime | None = None) -> dict[str, str]:
    """Fresh values for every secret an installation needs (docs/operations.md "Secrets"), each checked the
    way tempa-api checks it at startup. The collector's TEMPA_COLLECTOR_TOKEN is
    TEMPA_OTEL_COLLECTOR_TOKEN."""
    when = now or datetime.now(UTC)
    seed = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    values = {
        "TEMPA_TOKEN_SECRET": _random_b64(48),
        "TEMPA_SIGNING_KEY_ID": f"tempa-{when:%Y-%m}",
        "TEMPA_SIGNING_PRIVATE_KEY": seed,
        "TEMPA_TELEMETRY_TOKEN_SECRET": _random_b64(48),
        "TEMPA_TELEMETRY_PSEUDONYM_SECRET": _random_b64(48),
        "TEMPA_OTEL_COLLECTOR_TOKEN": _random_b64(48),
        "TEMPA_WEB_SESSION_SECRET": _random_b64(48),
        "TEMPA_SECRETS_KEK": _random_b64(32),
    }
    SigningKey.from_seed(values["TEMPA_SIGNING_KEY_ID"], seed)
    parse_kek(values["TEMPA_SECRETS_KEK"], "TEMPA_SECRETS_KEK")
    Settings(token_secret=values["TEMPA_TOKEN_SECRET"])
    return values


def render_secrets(values: Mapping[str, str], form: str) -> str:
    if form == "json":
        return json.dumps(dict(values), indent=2) + "\n"
    lines = [
        "# Tempa installation secrets (tempa-admin init-secrets). Put them in your secret store, then delete",
        "# this file. TEMPA_WEB_SESSION_SECRET is tempa-web's; the OTEL collector's TEMPA_COLLECTOR_TOKEN is",
        "# TEMPA_OTEL_COLLECTOR_TOKEN. Keep every old TEMPA_SECRETS_KEK while a backup needs it.",
    ]
    return "\n".join([*lines, *(f"{name}={value}" for name, value in values.items())]) + "\n"


def write_private(path: Path, content: str) -> None:
    """A new file only its owner reads (0600); refuses to overwrite one."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise AdminError(f"{path} exists already: secrets are never overwritten") from None
    with os.fdopen(descriptor, "w") as handle:
        handle.write(content)


# --- migrate ---------------------------------------------------------------------------------------------


def alembic_config(database_url: str) -> Config:
    config = Config(str(API_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def migrate(settings: Settings) -> None:
    """`alembic upgrade heads` against TEMPA_DATABASE_URL (the schema owner, as the migrate init
    container)."""
    command.upgrade(alembic_config(settings.database_url), "heads")


# --- bootstrap-owner -------------------------------------------------------------------------------------


def bootstrap_owner(
    session: Session, settings: Settings, email: str, tenant_id: str | None = None, name: str | None = None
) -> Invited:
    """A pending invite as platform_owner of the tenant (by default the home tenant, which is created when it
    is not there yet, with its tenant node): the first owner of a fresh installation, whatever login they
    use. Mailed when a transport is configured, else the answer holds the accept link. Commits."""
    tenant_id = tenant_id or home_tenant(settings)
    address = email.strip().lower()
    if "@" not in address:
        raise AdminError(f"{email!r} is not an e-mail address")
    bind_tenant(session, tenant_id)
    with system_context(session, "admin: bootstrap the first platform owner"):
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            try:
                lifecycle.refuse_taken_id(session, tenant_id)
            except lifecycle.LifecycleError as exc:
                raise AdminError(str(exc)) from exc
            tenant, _ = lifecycle.insert_tenant(session, tenant_id, name or tenant_id, {})
    root = session.scalar(select(Node).where(Node.tenant_id == tenant_id, Node.key == tenant_id))
    if root is None:
        # A tenant row from before its first config (a sign-in made it): its node, as a new tenant gets.
        root = Node(
            tenant_id=tenant_id, key=tenant_id, kind="tenant", name=tenant.name, path=ltree_path([tenant_id])
        )
        session.add(root)
        session.flush()
    invited = lifecycle.invite_owner(
        session, settings, transport_for(settings), root, address, "tempa-admin", by="admin"
    )
    session.commit()
    return invited


# --- backup and restore ----------------------------------------------------------------------------------


def libpq_environment(database_url: str) -> dict[str, str]:
    """The PG* variables for pg_dump and pg_restore: the password never goes on the command line."""
    url = make_url(database_url)
    values = {
        "PGHOST": url.host,
        "PGPORT": str(url.port) if url.port else None,
        "PGUSER": url.username,
        "PGPASSWORD": url.password if isinstance(url.password, str) else None,
        "PGDATABASE": url.database,
        "PGSSLMODE": url.query.get("sslmode") if isinstance(url.query.get("sslmode"), str) else None,
    }
    return {key: str(value) for key, value in values.items() if value}


def _shown(url: URL) -> str:
    """The database as a libpq URL to print: its password a placeholder (the vault has it)."""
    user = f"{url.username}:<password>@" if url.username else ""
    port = f":{url.port}" if url.port else ""
    sslmode = url.query.get("sslmode")
    query = f"?sslmode={sslmode}" if isinstance(sslmode, str) else ""
    return f"postgresql://{user}{url.host or ''}{port}/{url.database or ''}{query}"


@dataclass(frozen=True)
class Backup:
    dump: Path | None
    """The file pg_dump wrote; None when pg_dump is not in the image (then `commands` say what to run)."""
    manifest: dict[str, Any]
    commands: list[str]


Runner = Callable[..., Any]


def backup(settings: Settings, out_dir: Path, run: Runner = subprocess.run) -> Backup:
    """`pg_dump -Fc` of the whole database (docs/operations/backup-restore.md) and a manifest next to it:
    version, migration, time, the KEK's id (never the key). Without pg_dump: the commands to run elsewhere."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    dump = out_dir / f"tempa-{stamp}.dump"
    url = make_url(settings.database_url)
    manifest: dict[str, Any] = {
        "format": "tempa.backup",
        "created_at": datetime.now(UTC).isoformat(),
        "version": settings.version,
        "database": url.database,
        "migration": _current_revision(settings),
        "kek_id": kek.active_id if (kek := kek_provider(settings)) else None,
        "not_included": {
            "telemetry": "ClickHouse: back it up separately (docs/operations/backup-restore.md)",
            "secrets": "in the secret store; keep the KEK version this backup needs",
        },
    }
    pg_dump = shutil.which("pg_dump")
    if pg_dump is None:
        command_line = f"pg_dump -Fc --no-owner -f {dump.name} '{_shown(url)}'"
        return Backup(None, manifest, [command_line])
    run(
        [pg_dump, "-Fc", "--no-owner", "-f", str(dump)],
        env=os.environ | libpq_environment(settings.database_url),
        check=True,
    )
    manifest |= {"file": dump.name, "sha256": hashlib.sha256(dump.read_bytes()).hexdigest()}
    (out_dir / f"{dump.name}.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return Backup(dump, manifest, [])


def restore(settings: Settings, dump: Path, confirm: str, run: Runner = subprocess.run) -> list[str]:
    """`pg_restore --clean --if-exists` of a backup into TEMPA_DATABASE_URL, which `confirm` must name; the
    steps after it, or, without pg_restore, the commands to run. Restore into a new database, never over the
    damaged one (docs/operations/backup-restore.md)."""
    url = make_url(settings.database_url)
    if confirm != url.database:
        raise AdminError(f"--confirm must be the database name of TEMPA_DATABASE_URL ({url.database!r})")
    if not dump.is_file():
        raise AdminError(f"no backup file {dump}")
    after = ["tempa-admin migrate", "python -m tempa_api.audit verify", "tempa-admin doctor"]
    pg_restore = shutil.which("pg_restore")
    if pg_restore is None:
        return [f"pg_restore --clean --if-exists --no-owner -d '{_shown(url)}' {dump}", *after]
    arguments = [pg_restore, "--clean", "--if-exists", "--no-owner", "-d", str(url.database), str(dump)]
    run(arguments, env=os.environ | libpq_environment(settings.database_url), check=True)
    return after


# --- upgrade-check ---------------------------------------------------------------------------------------


def _current_revision(settings: Settings) -> list[str] | None:
    """The database's migration revisions ([] for an empty database), or None when it does not answer."""
    try:
        engine = create_engine(settings.database_url)
        try:
            with engine.connect() as conn:
                if not inspect(conn).has_table("alembic_version"):
                    return []
                return sorted(conn.scalars(text("SELECT version_num FROM alembic_version")))
        finally:
            engine.dispose()
    except SQLAlchemyError:
        return None


def pending_migrations(current: list[str], script: ScriptDirectory) -> list[str]:
    """The revisions `alembic upgrade heads` would apply, oldest first."""
    heads = script.get_heads()
    pending = [rev.revision for rev in script.iterate_revisions(tuple(heads), tuple(current) or "base")]
    return list(reversed(pending))


def upgrade_check(settings: Settings) -> dict[str, Any]:
    """What an upgrade to this image would do: its version, the database's migration and the pending ones,
    and the modules this image would load (and why one would not)."""
    script = ScriptDirectory(str(MIGRATIONS))
    current = _current_revision(settings)
    known = {rev.revision for rev in script.walk_revisions()}
    report: dict[str, Any] = {"version": settings.version, "package": __version__, "module_api": API_VERSION}
    if current is None:
        report["database"] = {"reachable": False}
    else:
        unknown = [rev for rev in current if rev not in known]
        report["database"] = {
            "reachable": True,
            "current": current,
            "heads": sorted(script.get_heads()),
            "unknown": unknown,
            "pending": [] if unknown else pending_migrations(current, script),
        }
    try:
        report["modules"] = [
            {"id": m.id, "version": m.version, "api_version": m.api_version} for m in discover()
        ]
    except ModuleError as exc:
        report["modules"] = {"error": str(exc)}
    return report


# --- support-bundle --------------------------------------------------------------------------------------


def _strip_credentials(value: str) -> str:
    parts = urlsplit(value)
    if not parts.netloc or "@" not in parts.netloc:
        return value
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, f"{REDACTED}@{host}", parts.path, "", ""))


def redact(name: str, value: Any) -> Any:
    """A setting as a support bundle may show it: secrets as whether they are set, e-mail addresses and
    other personal data as a count or `<redacted>`, URLs without their credentials and query."""
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    if name not in NOT_SENSITIVE and SENSITIVE.search(name):
        return "<set>" if value else "<unset>"
    if isinstance(value, dict):
        return {k: redact(f"{name}.{k}", v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        if any(isinstance(v, str | dict) and "@" in json.dumps(v, default=str) for v in value):
            return f"<{len(value)} redacted>"
        return [redact(name, v) for v in value]
    if isinstance(value, str):
        if "://" in value:
            return _strip_credentials(value)
        if "@" in value:
            return REDACTED
    return value


def redacted_settings(settings: Settings) -> dict[str, Any]:
    return {name: redact(name, getattr(settings, name)) for name in sorted(type(settings).model_fields)}


def recent_errors(session: Session) -> dict[str, Any]:
    """Counts of what failed in the last 7 days, per tenant: config syncs, notification mails and audit
    forwarding. Counts and times only: an error's text can name a repository or a person. Reviewed system
    context: every tenant's rows, counted."""
    since = datetime.now(UTC) - ERROR_WINDOW
    with system_context(session, "admin: support bundle error counts"):
        syncs = session.execute(
            select(ConfigSyncRun.tenant_id, func.count(), func.max(ConfigSyncRun.created_at))
            .where(ConfigSyncRun.error.is_not(None), ConfigSyncRun.created_at >= since)
            .group_by(ConfigSyncRun.tenant_id)
        ).all()
        mails = session.execute(
            select(NotificationDelivery.tenant_id, func.count(), func.max(NotificationDelivery.created_at))
            .where(NotificationDelivery.status == "failed", NotificationDelivery.created_at >= since)
            .group_by(NotificationDelivery.tenant_id)
        ).all()
        forwarding = session.execute(
            select(AuditForwarding.tenant_id, func.count(), func.max(AuditForwarding.updated_at))
            .where(AuditForwarding.last_error.is_not(None))
            .group_by(AuditForwarding.tenant_id)
        ).all()

    def rows(found: Any) -> list[dict[str, Any]]:
        return [{"tenant": t, "count": n, "last": last.isoformat() if last else None} for t, n, last in found]

    return {
        "since": since.isoformat(),
        "config_sync": rows(syncs),
        "mail": rows(mails),
        "audit_forwarding": rows(forwarding),
    }


def support_bundle(settings: Settings, engine: Engine | None = None) -> dict[str, Any]:
    """What a person helping with an installation needs, without a secret or personal data: versions,
    settings redacted, health and counts of recent errors."""
    bundle: dict[str, Any] = {
        "format": "tempa.support-bundle",
        "created_at": datetime.now(UTC).isoformat(),
        "version": settings.version,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "settings": redacted_settings(settings),
        "upgrade": upgrade_check(settings),
        "doctor": [check.json() for check in doctor(settings, network=False)],
    }
    owned = engine is None
    engine = engine or create_engine(settings.database_url)
    try:
        with Session(engine) as session:
            bundle["recent_errors"] = recent_errors(session)
    except SQLAlchemyError as exc:
        bundle["recent_errors"] = {"error": type(exc).__name__}
    finally:
        if owned:
            engine.dispose()
    return bundle


# --- doctor ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    """`ok`, `warn` (works, but look at it) or `fail`."""
    detail: str

    def json(self) -> dict[str, str]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


def _database(settings: Settings) -> list[Check]:
    try:
        engine = create_engine(settings.database_url)
        try:
            with Session(engine) as session:
                rls, role = rls_mode(session), db_role(session)
        finally:
            engine.dispose()
    except SQLAlchemyError as exc:
        return [Check("database", "fail", f"cannot connect ({type(exc).__name__})")]
    checks = [Check("database", "ok", "connects")]
    checks.append(
        Check("row-level security", "ok" if rls == "enforced" else "fail", f"{rls} for this role (TEMPA-051)")
    )
    checks.append(
        Check(
            "database role",
            "ok" if role == "app" else "warn",
            f"{role}: tempa-api should connect as the app role, migrations as the owner (TEMPA-172)",
        )
    )
    current = _current_revision(settings)
    heads = sorted(ScriptDirectory(str(MIGRATIONS)).get_heads())
    up_to_date = current == heads
    checks.append(
        Check(
            "migrations",
            "ok" if up_to_date else "fail",
            f"{current} (this image: {heads}); tempa-admin migrate",
        )
    )
    return checks


def _telemetry(settings: Settings) -> Check:
    probe = stores.probe(settings)
    if not probe.get("configured"):
        return Check("telemetry store", "warn", "not configured: KPIs answer 503")
    if probe.get("reachable"):
        return Check("telemetry store", "ok", f"{settings.telemetry_store_kind} answers")
    return Check("telemetry store", "fail", f"{settings.telemetry_store_kind}: {probe.get('error')}")


def _mail(settings: Settings, network: bool) -> Check:
    if settings.mail_transport == "none":
        return Check("mail", "warn", "no mail transport: invites hand out links, no e-mail sign-in")
    if settings.mail_transport != "smtp" or not network:
        return Check("mail", "ok", f"{settings.mail_transport} configured")
    host, port = settings.smtp_host or "", settings.smtp_port
    try:
        socket.create_connection((host, port), timeout=TIMEOUT).close()
    except OSError as exc:
        return Check("mail", "fail", f"smtp {host}:{port} unreachable ({type(exc).__name__})")
    return Check("mail", "ok", f"smtp {host}:{port} reachable")


def _logins(settings: Settings, network: bool) -> list[Check]:
    offered = (["entra"] if settings.entra_tenant_id else []) + settings.login_providers()
    if settings.email_login_on():
        offered.append("email")
    checks = [
        Check("logins", "ok" if offered else "fail", ", ".join(offered) or "no login provider configured")
    ]
    if settings.oidc_enabled() and network:
        provider = oidc_from_settings(settings)
        try:
            with httpx.Client() as client:
                provider.discovery(client)
            checks.append(Check("oidc", "ok", f"discovery of {settings.oidc_issuer} answers"))
        except ProviderError as exc:
            checks.append(Check("oidc", "fail", str(exc)))
    return checks


def _secrets(settings: Settings) -> list[Check]:
    checks = []
    for name in (
        "token_secret",
        "signing_private_key",
        "telemetry_token_secret",
        "telemetry_pseudonym_secret",
    ):
        value = getattr(settings, name)
        missing = not (value.get_secret_value() if isinstance(value, SecretStr) else value)
        if missing:
            checks.append(Check(f"TEMPA_{name.upper()}", "fail", "not set (tempa-admin init-secrets)"))
    kek = kek_provider(settings)
    checks.append(
        Check(
            "secret store",
            "ok" if kek else "warn",
            f"KEK {kek.active_id}" if kek else "TEMPA_SECRETS_KEK not set",
        )
    )
    return checks


def doctor(settings: Settings, *, network: bool = True) -> list[Check]:
    """Whether the installation can work: the database (connection, row-level security, role, migrations),
    the telemetry store, mail, the logins and the secrets. `network=False` skips the checks that reach out
    to the mail server and the OIDC provider."""
    return [
        *_database(settings),
        _telemetry(settings),
        _mail(settings, network),
        *_logins(settings, network),
        *_secrets(settings),
    ]
