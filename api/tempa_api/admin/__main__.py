"""`tempa-admin` / `python -m tempa_api.admin` (TEMPA-335): see the package docstring and docs/operations.md.

Exit codes: 0 done (doctor: every check ok or warn), 1 failed (doctor: a check failed), 2 refused (bad
arguments, a file that exists, a wrong --confirm).
"""

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from alembic.util import CommandError
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tempa_api import admin, status_report
from tempa_api.admin import AdminError
from tempa_api.config import Settings, get_settings
from tempa_api.modules.loader import load_modules


def _init_secrets(args: argparse.Namespace, out: TextIO) -> int:
    content = admin.render_secrets(admin.new_secrets(), args.format)
    if args.out:
        admin.write_private(Path(args.out), content)
        print(f"wrote the secrets to {args.out} (mode 0600); move them to your secret store", file=out)
    else:
        out.write(content)
    return 0


def _migrate(args: argparse.Namespace, out: TextIO) -> int:
    try:
        admin.migrate(_settings())
    except (CommandError, SQLAlchemyError) as exc:
        print(f"failed: {exc}", file=out)
        return 1
    print("the database is on this image's migrations", file=out)
    return 0


def _bootstrap_owner(args: argparse.Namespace, out: TextIO) -> int:
    settings = _settings()
    engine = create_engine(settings.database_url)
    try:
        with Session(engine, expire_on_commit=False) as session:
            invited = admin.bootstrap_owner(session, settings, args.email, args.tenant, args.name)
    finally:
        engine.dispose()
    tenant = invited.invitation.tenant_id
    if invited.delivered:
        print(f"invited {args.email} as platform_owner of {tenant}; the invite went out by mail", file=out)
    else:
        print(f"invited {args.email} as platform_owner of {tenant}; send them this link:", file=out)
        print(invited.accept_url, file=out)
    return 0


def _backup(args: argparse.Namespace, out: TextIO) -> int:
    result = admin.backup(_settings(), Path(args.out))
    if result.dump is None:
        print("pg_dump is not in this image; run this where it is (the vault has the password):", file=out)
        for line in result.commands:
            print(f"  {line}", file=out)
        print(json.dumps(result.manifest, indent=2), file=out)
        return 0
    print(f"wrote {result.dump} and {result.dump}.json; keep the KEK version it needs", file=out)
    return 0


def _restore(args: argparse.Namespace, out: TextIO) -> int:
    steps = admin.restore(_settings(), Path(args.dump), args.confirm)
    print("then run:" if "pg_restore" not in steps[0] else "pg_restore is not in this image; run:", file=out)
    for step in steps:
        print(f"  {step}", file=out)
    return 0


def _upgrade_check(args: argparse.Namespace, out: TextIO) -> int:
    report = admin.upgrade_check(_settings())
    print(json.dumps(report, indent=2), file=out)
    database = report["database"]
    if not database.get("reachable") or database.get("unknown") or isinstance(report["modules"], dict):
        return 1
    return 0


def _support_bundle(args: argparse.Namespace, out: TextIO) -> int:
    content = json.dumps(admin.support_bundle(_settings()), indent=2, default=str) + "\n"
    if args.out:
        admin.write_private(Path(args.out), content)
        print(f"wrote {args.out}: no secret or personal data in it; check it before you send it", file=out)
    else:
        out.write(content)
    return 0


def _doctor(args: argparse.Namespace, out: TextIO) -> int:
    checks = admin.doctor(_settings(), network=not args.offline)
    width = max(len(c.name) for c in checks)
    for check in checks:
        print(f"{check.status:<4}  {check.name:<{width}}  {check.detail}", file=out)
    return 1 if any(c.status == "fail" for c in checks) else 0


def _status_report(args: argparse.Namespace, out: TextIO) -> int:
    """The opt-in status report (TEMPA-346): `--dry-run` prints it (JSON on stdout, whether it is sent on
    stderr); without it, sends one now."""
    settings = _settings()
    active = load_modules()
    on = status_report.configured(settings)
    if args.dry_run:
        engine = create_engine(settings.database_url)
        try:
            with Session(engine) as session:
                report = status_report.build_report(session, settings, active)
        finally:
            engine.dispose()
        print(json.dumps(report, indent=2), file=out)
        if on:
            print(
                f"status reporting is on: tempa-api sends this daily to {settings.status_report_url}",
                file=sys.stderr,
            )
        else:
            print(
                "status reporting is off: nothing is sent (docs/operations.md, Status report)",
                file=sys.stderr,
            )
        return 0
    if not on:
        raise AdminError("status reporting is off: set TEMPA_STATUS_REPORT_URL and TEMPA_STATUS_REPORT_TOKEN")
    status = status_report.report_once(settings, active)
    print(f"sent the status report: HTTP {status}", file=out)
    return 0 if status is not None and status < 400 else 1


def _settings() -> Settings:
    return get_settings()


Handler = Callable[[argparse.Namespace, TextIO], int]


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="tempa-admin", description="Run a Tempa installation (TEMPA-335).")
    commands = root.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init-secrets", help="new values for the installation's secrets")
    init.add_argument("--out", help="write them to this new file (0600) instead of printing them")
    init.add_argument("--format", choices=("env", "json"), default="env")
    commands.add_parser("migrate", help="alembic upgrade heads (as the schema owner)")
    owner = commands.add_parser("bootstrap-owner", help="invite the first platform owner")
    owner.add_argument("email")
    owner.add_argument(
        "--tenant", help="default: the home tenant (TEMPA_TENANT_ID or TEMPA_DEDICATED_TENANT)"
    )
    owner.add_argument("--name", help="the tenant's name when it is created")
    backup = commands.add_parser("backup", help="pg_dump of the database and a manifest")
    backup.add_argument("--out", default=".", help="the folder for the dump (default: here)")
    restore = commands.add_parser("restore", help="pg_restore of a backup into TEMPA_DATABASE_URL")
    restore.add_argument("dump")
    restore.add_argument("--confirm", required=True, help="the database name of TEMPA_DATABASE_URL")
    commands.add_parser("upgrade-check", help="version, pending migrations, modules")
    bundle = commands.add_parser("support-bundle", help="versions, redacted settings, health, error counts")
    bundle.add_argument("--out", help="write it to this new file instead of printing it")
    doctor = commands.add_parser("doctor", help="check the database, telemetry, mail, logins and secrets")
    doctor.add_argument("--offline", action="store_true", help="skip the mail server and OIDC provider")
    report = commands.add_parser("status-report", help="the opt-in status report to Devleaps (TEMPA-346)")
    report.add_argument("--dry-run", action="store_true", help="print what would be sent; send nothing")
    return root


HANDLERS: dict[str, Handler] = {
    "init-secrets": _init_secrets,
    "migrate": _migrate,
    "bootstrap-owner": _bootstrap_owner,
    "backup": _backup,
    "restore": _restore,
    "upgrade-check": _upgrade_check,
    "support-bundle": _support_bundle,
    "doctor": _doctor,
    "status-report": _status_report,
}


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    args = parser().parse_args(argv)
    stream = out or sys.stdout
    try:
        return HANDLERS[args.command](args, stream)
    except AdminError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
