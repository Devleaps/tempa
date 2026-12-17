"""python -m tempa_api.secret_store status|rewrap — the tenant secret store's KEKs (TEMPA-053).

- `status`: how many secrets each KEK id wraps, across tenants (names and values are never printed).
- `rewrap`: after a KEK rotation (`TEMPA_SECRETS_KEK` new, `TEMPA_SECRETS_KEK_PREVIOUS` old), re-wrap every
  data key that is not under the active KEK; exit 1 when one could not be (its KEK is not configured).
"""

import argparse
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.config import get_settings
from tempa_api.db import get_engine
from tempa_api.db.models import TenantSecret
from tempa_api.db.rls import system_context
from tempa_api.secret_store import InvalidKek, kek_provider
from tempa_api.services import mcp_sign_in
from tempa_api.services.tenant_secrets import rewrap_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tempa_api.secret_store")
    parser.add_argument("command", choices=["status", "rewrap"])
    parser.add_argument("--database-url", help="defaults to TEMPA_DATABASE_URL")
    args = parser.parse_args(argv)

    settings = get_settings()
    if args.database_url:
        settings = settings.model_copy(update={"database_url": args.database_url})
    try:
        kek = kek_provider(settings)
    except InvalidKek as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if kek is None:
        print("the secret store is off: TEMPA_SECRETS_KEK is not set", file=sys.stderr)
        return 2
    # Every tenant's secrets: without the system context row-level security would show none.
    with Session(get_engine(settings)) as session, system_context(session, "secret store maintenance"):
        if args.command == "rewrap":
            done, failed = rewrap_all(session, kek)
            # The people's own sign-ins to MCP servers and Tempa's client secrets there (TEMPA-283).
            more, more_failed = mcp_sign_in.rewrap_all(session, kek)
            done, failed = done + more, failed + more_failed
            session.commit()
            print(f"re-wrapped {done} data key(s) with {kek.active_id}; {failed} failed")
            if failed:
                return 1
        counts = session.execute(
            select(TenantSecret.kek_id, func.count())
            .group_by(TenantSecret.kek_id)
            .order_by(TenantSecret.kek_id)
        ).all()
    for kek_id, count in counts:
        marker = " (active)" if kek_id == kek.active_id else ""
        print(f"{kek_id}{marker}: {count} secret(s)")
    if not counts:
        print("no secrets stored")
    return 0


if __name__ == "__main__":
    sys.exit(main())
