"""Per-tenant restore and the restore drill (TEMPA-130, docs/operations/backup-restore.md).

    python -m tempa_api.restore export --tenant acme --out acme.json [--database-url URL]
    python -m tempa_api.restore tenant --export acme.json --operator you@example.com --confirm acme
    python -m tempa_api.restore drill --database-url postgresql+psycopg://tempa:tempa@127.0.0.1:55441/postgres
    python -m tempa_api.restore export-secrets --tenant acme --out acme.secrets.json
    python -m tempa_api.restore import --export acme.json --secrets acme.secrets.json \
        --operator you@example.com --confirm acme

`export` reads one tenant (for example from a scratch copy of a backup); `tenant` writes it back into the
installation at TEMPA_DATABASE_URL, suspended. Both are operator work on a tempa-api pod or a scratch copy,
done by a person. `drill` runs the whole path on fictional tenants and refuses anything but a local server.
`export-secrets` and `import` move a tenant to another installation (TEMPA-337, docs/operations/dedicated.md):
the secrets file's passphrase comes from TEMPA_TRANSFER_PASSPHRASE or is asked for.

Exit codes: 0 done, 1 failed, 2 refused (bad arguments, an existing tenant, a non-local drill server).
"""

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tempa_api.config import get_settings
from tempa_api.db.rls import bind_tenant
from tempa_api.restore import drill
from tempa_api.secret_store import kek_provider
from tempa_api.services import lifecycle
from tempa_api.services.lifecycle import LifecycleError
from tempa_api.services.tenant_restore import import_tenant, restore_tenant
from tempa_api.services.tenant_transfer import seal_secrets

PASSPHRASE_VARIABLE = "TEMPA_TRANSFER_PASSPHRASE"


def _export(args: argparse.Namespace) -> int:
    engine = create_engine(args.database_url or get_settings().database_url)
    with Session(engine, expire_on_commit=False) as session, Path(args.out).open("wb") as out:
        bind_tenant(session, args.tenant)
        for chunk in lifecycle.export_tenant(session, args.tenant, args.operator or "tempa-restore"):
            out.write(chunk)
    print(f"exported {args.tenant} to {args.out}")
    return 0


def _tenant(args: argparse.Namespace) -> int:
    export = json.loads(Path(args.export).read_bytes())
    if export.get("tenant") != args.confirm:
        print(
            f"refused: --confirm must be the export's tenant id ({export.get('tenant')!r})", file=sys.stderr
        )
        return 2
    settings = get_settings()
    with Session(create_engine(settings.database_url), expire_on_commit=False) as session:
        try:
            restored = restore_tenant(session, settings, export, args.operator)
        except LifecycleError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
    print(json.dumps({"tenant": restored.tenant_id, "rows": restored.rows, "seconds": restored.seconds}))
    for name, why in sorted(restored.not_restored.items()):
        print(f"not restored: {name}: {why}")
    for warning in restored.warnings:
        print(f"warning: {warning}")
    print(f"{restored.tenant_id} is suspended: check it, then reactivate it in the operator console")
    return 0


def passphrase() -> str:
    """The secrets file's passphrase: `TEMPA_TRANSFER_PASSPHRASE` (for scripts), else asked for without
    echo. Never an argument: it would land in the shell history and the process list."""
    return os.environ.get(PASSPHRASE_VARIABLE) or getpass.getpass("Passphrase of the secrets file: ")


def _export_secrets(args: argparse.Namespace) -> int:
    settings = get_settings()
    kek = kek_provider(settings)
    if kek is None:
        print("refused: TEMPA_SECRETS_KEK is not set: there are no secrets to export", file=sys.stderr)
        return 2
    engine = create_engine(args.database_url or settings.database_url)
    with Session(engine) as session:
        bind_tenant(session, args.tenant)
        try:
            document = seal_secrets(session, kek, args.tenant, passphrase())
        except LifecycleError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
    Path(args.out).write_text(json.dumps(document))
    print(
        f"sealed {document['count']} secrets of {args.tenant} into {args.out}; pass the phrase on separately"
    )
    return 0


def _import(args: argparse.Namespace) -> int:
    export = json.loads(Path(args.export).read_bytes())
    if export.get("tenant") != args.confirm:
        print(
            f"refused: --confirm must be the export's tenant id ({export.get('tenant')!r})", file=sys.stderr
        )
        return 2
    secrets = json.loads(Path(args.secrets).read_bytes()) if args.secrets else None
    settings = get_settings()
    with Session(create_engine(settings.database_url), expire_on_commit=False) as session:
        try:
            imported = import_tenant(
                session,
                settings,
                export,
                args.operator,
                secrets=secrets,
                passphrase=passphrase() if secrets is not None else None,
                activate=args.activate,
            )
        except LifecycleError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
    print(json.dumps({"tenant": imported.tenant_id, "status": imported.status, "rows": imported.rows}))
    for name, why in sorted(imported.not_restored.items()):
        print(f"not imported: {name}: {why}")
    for warning in imported.warnings:
        print(f"warning: {warning}")
    return 0


def _drill(args: argparse.Namespace) -> int:
    try:
        report = drill.run(args.database_url)
    except drill.NotLocal as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    log = drill.markdown(report)
    if args.log:
        Path(args.log).write_text(log)
    print(log)
    return 0 if report.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tempa_api.restore", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="export one tenant to a file")
    export.add_argument("--tenant", required=True)
    export.add_argument("--out", required=True)
    export.add_argument("--database-url", help="default: TEMPA_DATABASE_URL")
    export.add_argument("--operator", help="recorded as exported_by in the file")
    tenant = commands.add_parser("tenant", help="restore one tenant from its export, suspended")
    tenant.add_argument("--export", required=True)
    tenant.add_argument("--operator", required=True, help="your e-mail, for both audit logs")
    tenant.add_argument("--confirm", required=True, help="the tenant id again")
    secrets = commands.add_parser(
        "export-secrets", help="the tenant's secrets in a passphrase-sealed file, for a move (TEMPA-337)"
    )
    secrets.add_argument("--tenant", required=True)
    secrets.add_argument("--out", required=True)
    secrets.add_argument("--database-url", help="default: TEMPA_DATABASE_URL")
    imported = commands.add_parser("import", help="import a tenant exported on another installation")
    imported.add_argument("--export", required=True)
    imported.add_argument("--secrets", help="the secrets file of export-secrets (asks for its passphrase)")
    imported.add_argument("--operator", required=True, help="your e-mail, for the audit log")
    imported.add_argument("--confirm", required=True, help="the tenant id again")
    imported.add_argument("--activate", action="store_true", help="active at once instead of suspended")
    run = commands.add_parser("drill", help="the restore drill on fictional tenants, local Postgres only")
    run.add_argument("--database-url", required=True, help="a superuser URL of a local server (localhost)")
    run.add_argument("--log", help="also write the drill log to this file")
    args = parser.parse_args(argv)
    handlers = {
        "export": _export,
        "tenant": _tenant,
        "export-secrets": _export_secrets,
        "import": _import,
        "drill": _drill,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
