"""python -m tempa_api.audit verify — check every tenant's audit hash chain (exit 1 when one is broken).

python -m tempa_api.audit purge — the purge job (TEMPA-227): erase the audit log and `tenants` row of every
tenant that has been `deleting` for at least `--min-age-hours` (default 24). Runs with the schema owner's URL
(the `migrate` initContainer's credentials): tempa-api's app role may not run it. Exit 1 when a tenant could
not be purged because rows of it are left.
"""

import argparse
import sys
from datetime import timedelta

from sqlalchemy.orm import Session

from tempa_api.audit import verify
from tempa_api.config import Settings, get_settings
from tempa_api.db import get_engine
from tempa_api.db.rls import system_context
from tempa_api.services import lifecycle
from tempa_api.tenancy import home_tenant


def run_verify(settings: Settings) -> int:
    # Every tenant's chain: without the system context row-level security would show no rows at all.
    with Session(get_engine(settings)) as session, system_context(session, "audit chain verification"):
        result = verify(session)
    if result.ok:
        print(f"audit log intact: {result.checked} rows in {result.tenants} tenant chain(s)")
        return 0
    print(
        f"audit log TAMPERED at row {result.broken_at} (tenant {result.tenant_id}): {result.reason}",
        file=sys.stderr,
    )
    return 1


def run_purge(settings: Settings, home: str, min_age: timedelta) -> int:
    with Session(get_engine(settings)) as session:
        results = lifecycle.purge_deleted_tenants(session, home=home, min_age=min_age)
    failed = 0
    for result in results:
        if result.purged:
            print(f"{result.tenant_id}: {result.audit_rows} audit row(s) erased, tenant row deleted")
        else:
            failed += 1
            print(
                f"{result.tenant_id}: not purged, rows of the tenant are left (finish its delete first)",
                file=sys.stderr,
            )
    print(f"audit purge: {len(results) - failed} tenant(s) purged, {failed} left")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tempa_api.audit")
    parser.add_argument("command", choices=["verify", "purge"])
    parser.add_argument("--database-url", help="defaults to TEMPA_DATABASE_URL")
    parser.add_argument(
        "--home", help="purge: the tenant that records the purge (defaults to TEMPA_TENANT_ID)"
    )
    parser.add_argument(
        "--min-age-hours",
        type=float,
        default=lifecycle.AUDIT_PURGE_MIN_AGE.total_seconds() / 3600,
        help="purge: how long a tenant must have been deleting (default 24)",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    if args.database_url:
        settings = settings.model_copy(update={"database_url": args.database_url})
    if args.command == "verify":
        return run_verify(settings)
    if args.min_age_hours < 0:
        parser.error("--min-age-hours must be zero or more")
    return run_purge(settings, args.home or home_tenant(settings), timedelta(hours=args.min_age_hours))


if __name__ == "__main__":
    sys.exit(main())
