"""Access to the live config version and its loaded model."""

import json
import uuid
from functools import lru_cache

from sqlalchemy.orm import Session

from tempa_api.db.models import ConfigVersion, Tenant
from tempa_config.model import ConfigModel


@lru_cache(maxsize=32)
def _parse(version_id: uuid.UUID, snapshot_json: str) -> ConfigModel:
    # Keyed by version id: a version's snapshot never changes once stored.
    return ConfigModel.model_validate_json(snapshot_json)


def model_of(version: ConfigVersion) -> ConfigModel:
    if version.snapshot is None:
        raise ValueError(f"config version {version.id} has no snapshot")
    return _parse(version.id, json.dumps(version.snapshot, sort_keys=True))


def live_version(session: Session, tenant_id: str) -> ConfigVersion | None:
    tenant = session.get(Tenant, tenant_id)
    if tenant is None or tenant.live_config_version_id is None:
        return None
    return session.get(ConfigVersion, tenant.live_config_version_id)


def live_model(session: Session, tenant_id: str) -> tuple[ConfigVersion, ConfigModel] | None:
    version = live_version(session, tenant_id)
    if version is None or version.snapshot is None:
        return None
    return version, model_of(version)
