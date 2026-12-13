"""The seed command used by the end-to-end test (TEMPA-029)."""

import json

import pytest
from fastapi.testclient import TestClient

from tempa_api.config import Settings, get_settings
from tempa_api.devtools import main
from tests.auth_helpers import auth
from tests.conftest import CONFIG_FIXTURE


def test_refuses_without_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEMPA_DEVTOOLS", raising=False)
    assert main(["seed", "--config", str(CONFIG_FIXTURE), "--email", "x@example.com"]) == 2


def test_seed_publishes_and_logs_a_device_in(
    client: TestClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    get_settings.cache_clear()
    for key, value in {
        "TEMPA_DEVTOOLS": "1",
        "TEMPA_DATABASE_URL": settings.database_url,
        "TEMPA_PUBLIC_URL": settings.public_url,
        "TEMPA_TOKEN_SECRET": settings.token_secret,
    }.items():
        monkeypatch.setenv(key, value)
    try:
        code = main(
            ["seed", "--config", str(CONFIG_FIXTURE), "--email", "E2E@example.com", "--team", "team-data"]
        )
    finally:
        get_settings.cache_clear()
    assert code == 0
    creds = json.loads(capsys.readouterr().out)
    assert creds["endpoint"] == "https://tempa.test"
    assert creds["config_version"] == "devtools"
    me = client.get("/v1/me", headers=auth(creds["access_token"])).json()
    assert (me["email"], me["default_node"]) == ("e2e@example.com", "team-data")
    profile = client.get("/v1/config/versions", headers=auth(creds["access_token"]))
    assert profile.status_code == 403  # a developer, not an admin
