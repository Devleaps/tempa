"""Development and test helpers: python -m tempa_api.devtools seed --config <dir> --email <user>

Publishes a config folder as the live version (no GitHub needed) and creates a user with a device, then
prints the CLI's credentials.json for that device. Used by the end-to-end test and for local development;
it refuses to run unless TEMPA_DEVTOOLS=1, so it can never be used by accident against production.
"""

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.tokens import issue_access_token, new_secret
from tempa_api.config import Settings, get_settings
from tempa_api.db import get_engine
from tempa_api.db.models import ConfigVersion, Device, Member, Node, RefreshToken, Tenant, User
from tempa_api.db.rls import system_context
from tempa_api.services import config_store
from tempa_api.services.accounts import sign_in
from tempa_api.services.publish import find_version
from tempa_api.services.tree import sync_tree
from tempa_config import load_and_validate


def publish_folder(session: Session, path: Path, sha: str) -> ConfigVersion:
    model, issues = load_and_validate(path)
    if model is None:
        raise SystemExit("config is not valid:\n" + "\n".join(str(i) for i in issues))
    sync_tree(session, model)
    # A local folder is an `import` into the config store (TEMPA-078), named by `sha`.
    bundle = config_store.save(session, model.tenant.id, config_store.bundle_from_dir(path), "devtools")
    version = find_version(session, model.tenant.id, "import", sha)
    if version is None:
        version = ConfigVersion(
            tenant_id=model.tenant.id, source="import", source_ref=sha, created_by="devtools"
        )
        session.add(version)
    version.bundle_id = bundle.id
    version.status = "live"
    version.snapshot = model.model_dump(mode="json")
    version.validated_at = version.published_at = datetime.now(UTC)
    session.flush()
    tenant = session.get(Tenant, model.tenant.id)
    assert tenant is not None
    tenant.live_config_version_id = version.id
    session.flush()
    return version


def seed(
    session: Session, settings: Settings, config: Path, email: str, team: str | None, role: str, sha: str
) -> dict[str, Any]:
    version = publish_folder(session, config, sha)
    tenant_id = version.tenant_id
    user = session.scalar(select(User).where(User.tenant_id == tenant_id, User.email == email))
    if user is None:
        # A devtools login is an identity like any other (provider `devtools`, TEMPA-060), never verified.
        login = ProviderIdentity(
            provider="devtools", subject=email, email=email, email_verified=False, name=email.split("@")[0]
        )
        user = sign_in(session, login, tenant_id).user
    if team is not None:
        node = session.scalar(select(Node).where(Node.tenant_id == tenant_id, Node.key == team))
        if node is None:
            raise SystemExit(f"no node '{team}' in the config")
        user.default_node_id = node.id
        if session.get(Member, (user.id, node.id, role, "manual")) is None:
            session.add(Member(user_id=user.id, node_id=node.id, role=role, source="manual"))
    device = Device(user_id=user.id, name="devtools", last_seen_at=datetime.now(UTC))
    session.add(device)
    session.flush()
    refresh_raw, refresh_hash = new_secret("trt")
    session.add(
        RefreshToken(
            device_id=device.id, token_hash=refresh_hash, expires_at=datetime.now(UTC) + timedelta(days=1)
        )
    )
    session.commit()
    access = issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id=tenant_id)
    base = settings.public_url.rstrip("/")
    # The CLI's credentials.json (client/src/credentials.ts).
    return {
        "endpoint": base,
        "api_url": f"{base}/v1",
        "token_endpoint": f"{base}/v1/device/token",
        "logged_in_at": datetime.now(UTC).isoformat(),
        "access_token": access,
        "refresh_token": refresh_raw,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=settings.access_token_ttl_seconds)).isoformat(),
        "device_id": str(device.id),
        "user": {"id": str(user.id), "email": user.email, "name": user.name},
        "config_version": version.source_ref,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tempa_api.devtools")
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("seed", help="publish a config folder and create a logged-in device")
    s.add_argument("--config", type=Path, required=True)
    s.add_argument("--email", required=True)
    s.add_argument("--team", help="node id to make the user's default team")
    s.add_argument("--role", default="developer")
    s.add_argument("--sha", default="devtools")
    args = parser.parse_args(argv)
    if os.environ.get("TEMPA_DEVTOOLS") != "1":
        print("refusing to run: set TEMPA_DEVTOOLS=1 (development and tests only)", file=sys.stderr)
        return 2
    settings = get_settings()
    # Development and tests only (TEMPA_DEVTOOLS=1): the folder's tenant is only known once it is loaded.
    with (
        Session(get_engine(settings), expire_on_commit=False) as session,
        system_context(session, "devtools seed"),
    ):
        out = seed(session, settings, args.config, args.email.lower(), args.team, args.role, args.sha)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
