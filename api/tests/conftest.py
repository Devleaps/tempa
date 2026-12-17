"""The shared fixtures live in tests/plugin.py, a plugin, so the modules' tests (../modules/<id>/tests,
TEMPA-324) load the same ones. The helpers stay importable from here."""

import pytest

# Imported below before pytest loads it as the plugin: its asserts are rewritten all the same.
pytest.register_assert_rewrite("tests.plugin")

from tests.plugin import (  # noqa: E402
    APP_ROLE,
    CONFIG_FIXTURE,
    OWNER_ROLE,
    TEST_DATABASE_URL,
    alembic_config,
    owner_url,
    publish_config,
    role_url,
)

pytest_plugins = ["tests.plugin"]

__all__ = [
    "APP_ROLE",
    "CONFIG_FIXTURE",
    "OWNER_ROLE",
    "TEST_DATABASE_URL",
    "alembic_config",
    "owner_url",
    "publish_config",
    "role_url",
]
