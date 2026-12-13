"""Seed a local tempa-api database for tempa-web development, without Entra.

Publishes a config repo (default: the API test fixture) as the live version, signs in a few personas through
the same Entra-group sync a real login uses, gives each a device with a heartbeat, and prints a long-lived
device token per persona to use as TEMPA_WEB_DEV_TOKEN. Development only: never point it at a real database.

    cd api
    export TEMPA_DATABASE_URL=postgresql+psycopg://tempa@127.0.0.1:55432/tempa_web_dev
    export TEMPA_TOKEN_SECRET=local-dev-token-secret-at-least-32-bytes
    uv run alembic upgrade head
    uv run python ../scripts/web-dev-seed.py [path/to/config-repo]
    uv run uvicorn tempa_api.main:app --port 8000      # with the same two variables
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.entra import EntraClaims
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, Tenant
from tempa_api.services.tree import sync_tree
from tempa_api.services.users import record_role_changes, sync_entra_user
from tempa_config import load_and_validate

FIXTURE = Path(__file__).parents[1] / "api" / "tests" / "fixtures" / "config" / "valid"
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"

# (email, name, Entra groups of the fixture, device: (os, cli, days since last heartbeat, in sync))
PERSONAS = [
    ("owner@example.com", "Olivia Owner", ["grp-platform-owners"], ("macOS 26", "0.1.0", 0, True)),
    ("auditor@example.com", "Arno Auditor", ["grp-auditors"], None),
    ("nl-admin@example.com", "Nina Admin", ["grp-nl-admins"], None),
    ("lead@example.com", "Lars Lead", ["grp-platform", "grp-platform-leads"], ("macOS 26", "0.1.0", 0, True)),
    ("dev@example.com", "Dana Dev", ["grp-platform"], ("Ubuntu 24.04", "0.0.9", 1, False)),
    ("data@example.com", "Dirk Data", ["grp-data"], ("Windows 11", "0.1.0", 9, True)),
    ("data2@example.com", "Daphne Data", ["grp-data"], None),
]


def main() -> None:
    config_path = Path(sys.argv[1]) if len(sys.argv) > 1 else FIXTURE
    settings = Settings()
    if not settings.token_secret:
        raise SystemExit("Set TEMPA_TOKEN_SECRET (at least 32 bytes), the same value tempa-api runs with.")
    long_lived = settings.model_copy(update={"access_token_ttl_seconds": 30 * 86400})
    model, issues = load_and_validate(config_path)
    if model is None:
        raise SystemExit("\n".join(str(i) for i in issues))

    with Session(create_engine(settings.database_url), expire_on_commit=False) as db:
        sync_tree(db, model)
        version = db.scalar(select(ConfigVersion).where(ConfigVersion.git_sha == SHA))
        if version is None:
            version = ConfigVersion(
                tenant_id=model.tenant.id,
                git_sha=SHA,
                status="live",
                snapshot=model.model_dump(mode="json"),
                validated_at=datetime.now(UTC),
                published_at=datetime.now(UTC),
            )
            db.add(version)
            db.flush()
            audit.record(
                db,
                tenant_id=model.tenant.id,
                actor="github:dev-seed",
                action=audit.Action.CONFIG_PUBLISH,
                target=SHA,
                channel="webhook",
            )
        tenant = db.get(Tenant, model.tenant.id)
        assert tenant is not None
        tenant.live_config_version_id = version.id
        db.commit()

        print("# tempa-web dev tokens (valid 30 days); restart `pnpm --filter @tempa/web dev` with one of:")
        for email, name, groups, device_spec in PERSONAS:
            claims = EntraClaims(
                subject=str(uuid.uuid5(uuid.NAMESPACE_DNS, email)),
                tenant_id=settings.entra_tenant_id or "dev",
                email=email,
                name=name,
                groups=frozenset(groups),
            )
            user, changes = sync_entra_user(db, settings.tenant_id, claims)
            record_role_changes(db, user, changes)
            device = db.scalar(select(Device).where(Device.user_id == user.id))
            if device is None:
                device = Device(user_id=user.id, name=f"{name.split()[0].lower()}-laptop")
                db.add(device)
            if device_spec:
                os_name, cli, days, in_sync = device_spec
                device.os = os_name
                device.cli_version = cli
                device.harness = "claude-code"
                device.harness_version = "2.1.0"
                device.profile_version = SHA if in_sync else "0000000000000000000000000000000000000000"
                device.last_seen_at = datetime.now(UTC) - timedelta(days=days)
            db.flush()
            token = issue_access_token(
                long_lived, user_id=user.id, device_id=device.id, tenant_id=user.tenant_id
            )
            db.commit()
            print(f"# {name} ({', '.join(groups)})\nTEMPA_WEB_DEV_TOKEN={token}\n")


if __name__ == "__main__":
    main()
