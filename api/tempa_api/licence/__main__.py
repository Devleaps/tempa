"""Issue and verify Tempa licences (TEMPA-323, docs/licence.md).

    python -m tempa_api.licence issue --key devleaps-licence.pem --key-id devleaps-2027 \
        --licence-id lic-0001 --customer "Example BV" --module evidence --developers 50 \
        --not-before 2027-01-01 --expires 2028-01-01 --grace-days 30 --out example.licence
    python -m tempa_api.licence verify example.licence
    python -m tempa_api.licence public-key --key devleaps-licence.pem

`issue` is Devleaps' side: it needs the private key, which never leaves Devleaps and is never in this
repository. It lives in the core for now and moves to tempa-enterprise with the first enterprise module
(TEMPA-324). `verify` checks a licence against the keys in this image (or `--public-key kid=key`) and prints
what it grants; it reads `TEMPA_LICENCE_FILE` without a file argument. `public-key` prints the public half of
a key for `PUBLIC_KEYS`.
"""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path

from cryptography.hazmat.primitives import serialization

from tempa_api.licence import PUBLIC_KEYS, LicenceError, LicencePayload, check, issue, private_key_from_pem
from tempa_api.profile.signing import b64url


def _moment(value: str) -> datetime:
    """A date (midnight UTC) or a date and time with a zone."""
    try:
        return datetime.combine(date.fromisoformat(value), time(), UTC)
    except ValueError:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise argparse.ArgumentTypeError(f"{value}: give a date or a time with a zone") from None
        return parsed


def _issue(args: argparse.Namespace) -> int:
    payload = LicencePayload(
        licence_id=args.licence_id,
        customer=args.customer,
        modules=tuple(args.module),
        developers=args.developers,
        not_before=args.not_before,
        expires=args.expires,
        grace_days=args.grace_days,
    )
    if payload.expires <= payload.not_before:
        print("refused: --expires must come after --not-before", file=sys.stderr)
        return 2
    token = issue(private_key_from_pem(Path(args.key).read_bytes()), args.key_id, payload)
    if args.out:
        Path(args.out).write_text(token + "\n")
        print(f"issued {payload.licence_id} for {payload.customer} to {args.out}")
    else:
        print(token)
    return 0


def _verify(args: argparse.Namespace) -> int:
    source = args.file or os.environ.get("TEMPA_LICENCE_FILE")
    if not source:
        print("refused: name a licence file or set TEMPA_LICENCE_FILE", file=sys.stderr)
        return 2
    keys = dict(PUBLIC_KEYS)
    for pair in args.public_key:
        key_id, _, value = pair.partition("=")
        keys[key_id] = value
    now = datetime.now(UTC)
    found = check(Path(source).read_text(), keys, now)
    if found.licence is None:
        print(f"not valid: {found.problem}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {"key_id": found.licence.key_id, "state": found.state(now)} | found.licence.payload.json_body(),
            indent=2,
        )
    )
    return 0


def _public_key(args: argparse.Namespace) -> int:
    key = private_key_from_pem(Path(args.key).read_bytes())
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    print(b64url(raw))
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m tempa_api.licence", description=__doc__.splitlines()[0])
    commands = root.add_subparsers(dest="command", required=True)

    issuing = commands.add_parser("issue", help="sign a licence (Devleaps only: needs the private key)")
    issuing.add_argument("--key", required=True, help="the Ed25519 private key, PEM")
    issuing.add_argument("--key-id", required=True, help="the key's id in PUBLIC_KEYS")
    issuing.add_argument("--licence-id", required=True)
    issuing.add_argument("--customer", required=True)
    issuing.add_argument("--module", action="append", required=True, help="a module the licence turns on")
    issuing.add_argument("--developers", type=int, default=None, help="the developers the licence covers")
    issuing.add_argument("--not-before", type=_moment, required=True, help="a date (UTC) or an ISO time")
    issuing.add_argument("--expires", type=_moment, required=True, help="a date (UTC) or an ISO time")
    issuing.add_argument("--grace-days", type=int, default=30)
    issuing.add_argument("--out", help="write the licence here instead of printing it")
    issuing.set_defaults(run=_issue)

    verifying = commands.add_parser("verify", help="check a licence and print what it grants")
    verifying.add_argument("file", nargs="?", help="the licence file (default: TEMPA_LICENCE_FILE)")
    verifying.add_argument(
        "--public-key", action="append", default=[], help="kid=key: another public key to accept"
    )
    verifying.set_defaults(run=_verify)

    public = commands.add_parser("public-key", help="print a private key's public half for PUBLIC_KEYS")
    public.add_argument("--key", required=True, help="the Ed25519 private key, PEM")
    public.set_defaults(run=_public_key)
    return root


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        code: int = args.run(args)
    except (LicenceError, OSError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
