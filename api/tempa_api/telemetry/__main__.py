"""Mint a telemetry token by hand, for local development and smoke tests.

    uv run python -m tempa_api.telemetry --tenant devleaps --user u1 --node team-platform --device d1

Reads TEMPA_TELEMETRY_TOKEN_SECRET and TEMPA_PUBLIC_URL like the API does. Production tokens come from
tempa-api itself, for an authenticated device.
"""

import argparse
import sys
from datetime import timedelta

from tempa_api.config import get_settings
from tempa_api.telemetry.token import Retention, TelemetryClaims, mint


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tempa_api.telemetry", description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--node", required=True)
    parser.add_argument("--device", required=True)
    parser.add_argument("--node-path")
    parser.add_argument("--team")
    parser.add_argument("--profile-version")
    parser.add_argument("--content", action="store_true", help="the node opted in to content capture")
    parser.add_argument("--ttl", type=int, help="lifetime in seconds")
    args = parser.parse_args(argv)

    settings = get_settings()
    if settings.telemetry_token_secret is None:
        print("TEMPA_TELEMETRY_TOKEN_SECRET is not set", file=sys.stderr)
        return 1
    claims = TelemetryClaims(
        sub=args.device,
        tenant=args.tenant,
        user=args.user,
        node=args.node,
        node_path=args.node_path,
        team=args.team,
        profile_version=args.profile_version,
        content=args.content,
        retention=Retention(),
    )
    token = mint(
        claims,
        secret=settings.telemetry_token_secret.get_secret_value(),
        issuer=settings.public_url.rstrip("/"),
        ttl=timedelta(seconds=args.ttl or settings.telemetry_token_ttl_seconds),
    )
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
