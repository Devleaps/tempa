"""The CLI version policy (TEMPA-114): supported versions, a minimum per tenant, update notices."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion
from tempa_api.services import cli_versions as cv
from tempa_api.services import tenant_settings as ts
from tempa_api.services.tenant_settings import ConfigOwnedSettings, PlatformSettings, SettingsPatch
from tests.auth_helpers import auth, entra_token
from tests.test_signed_profiles import device_token, signing  # noqa: F401 (the fixture)
from tests.test_tenant_isolation import SIDES

OWNER = SIDES["devleaps"].owner
DEV = entra_token("data@example.com", ["grp-data"])

# --- the policy (pure) --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "parsed"),
    [
        ("0.2.1", (0, 2, 1)),
        ("v0.2.1", (0, 2, 1)),
        ("0.2.1-rc.1", (0, 2, 1)),
        ("1.10.0+build.5", (1, 10, 0)),
        ("0.2", None),
        ("latest", None),
        ("", None),
        (None, None),
    ],
)
def test_parse(value: str | None, parsed: tuple[int, int, int] | None) -> None:
    assert cv.parse(value) == parsed


def test_the_higher_minimum_applies() -> None:
    assert cv.effective_minimum(None, None) is None
    assert cv.effective_minimum("0.2.0", None) == "0.2.0"
    assert cv.effective_minimum(None, "0.3.0") == "0.3.0"
    assert cv.effective_minimum("0.2.0", "0.10.0") == "0.10.0"  # numeric, not text order
    assert cv.effective_minimum("0.2.0", "0.1.9") == "0.2.0"  # a tenant never undercuts the installation


@pytest.mark.parametrize(
    ("cli", "minimum", "latest", "status"),
    [
        ("0.3.0", "0.2.0", "0.3.0", "current"),
        ("0.4.0", "0.2.0", "0.3.0", "current"),  # newer than advertised: a release before the api's setting
        ("0.2.5", "0.2.0", "0.3.0", "outdated"),
        ("0.2.0", "0.2.0", "0.3.0", "outdated"),  # the minimum itself is still supported
        ("0.1.9", "0.2.0", "0.3.0", "unsupported"),
        ("0.1.9", None, "0.3.0", "outdated"),
        ("0.0.0-dev", "0.2.0", "0.3.0", "unknown"),  # a development build is never nagged
        (None, "0.2.0", "0.3.0", "unknown"),  # a CLI from before TEMPA-114 does not say
        ("garbage", "0.2.0", "0.3.0", "unknown"),
    ],
)
def test_status(cli: str | None, minimum: str | None, latest: str, status: str) -> None:
    assert cv.status(cli, minimum, latest) == status


def test_update_header() -> None:
    assert cv.update_header("0.1.0", "0.2.0", "0.3.0") == "unsupported; minimum=0.2.0; latest=0.3.0"
    assert cv.update_header("0.2.0", "0.2.0", "0.3.0") == "outdated; latest=0.3.0"
    assert cv.update_header("0.3.0", "0.2.0", "0.3.0") is None
    assert cv.update_header(None, "0.2.0", "0.3.0") is None


def test_an_invalid_installation_minimum_fails_at_startup() -> None:
    with pytest.raises(ValidationError, match="release version"):
        Settings(min_cli_version="0.2")
    assert Settings(min_cli_version="0.2.0").min_cli_version == "0.2.0"


@pytest.mark.parametrize("value", ["0.2", "v0.2.0", "0.2.0-rc.1", "latest", 2])
def test_a_tenant_minimum_is_a_release_version(value: object) -> None:
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate({"min_cli_version": value})


@pytest.mark.parametrize(
    ("installation", "tenant", "effective", "source"),
    [
        (None, None, None, "default"),
        ("0.2.0", None, "0.2.0", "environment"),
        ("0.2.0", "0.3.0", "0.3.0", "tenant"),
        ("0.2.0", "0.1.0", "0.2.0", "environment"),
        (None, "0.3.0", "0.3.0", "tenant"),
    ],
)
def test_the_tenant_setting_with_the_installation_default(
    installation: str | None, tenant: str | None, effective: str | None, source: str
) -> None:
    settings = Settings(tenant_id="devleaps", min_cli_version=installation)
    stored = PlatformSettings(min_cli_version=tenant)
    for tenant_id in ("devleaps", "acme"):  # the installation's minimum applies to every tenant
        eff = ts.resolve(tenant_id, stored, ConfigOwnedSettings(), settings)
        assert (eff.min_cli_version, eff.sources["min_cli_version"]) == (effective, source)
        assert eff.platform_json()["min_cli_version"] == effective


# --- the API ------------------------------------------------------------------------------------------------


def test_discovery_reports_the_installation_policy(client: TestClient, settings: Settings) -> None:
    settings.latest_cli_version = "0.3.0"
    settings.min_cli_version = "0.2.0"
    cli = client.get("/.well-known/tempa.json").json()["cli"]
    assert cli == {"latest_version": "0.3.0", "min_version": "0.2.0", "package": "@devleaps/tempa"}


def profile_with(client: TestClient, token: str, cli: str | None) -> dict[str, str]:
    headers = auth(token) | ({"X-Tempa-Cli-Version": cli} if cli else {})
    response = client.get("/v1/profile", headers=headers, params={"harness": "claude-code"})
    assert response.status_code == 200, response.text
    return dict(response.headers)


def test_the_profile_tells_an_old_cli_to_update_without_refusing_it(
    client: TestClient,
    signing: Settings,  # noqa: F811 (the fixture)
    published: ConfigVersion,
    db: Session,
) -> None:
    signing.latest_cli_version = "0.3.0"
    signing.min_cli_version = "0.2.0"
    token = device_token(client, db, signing, DEV)
    assert profile_with(client, token, "0.1.4")["x-tempa-cli-update"] == (
        "unsupported; minimum=0.2.0; latest=0.3.0"
    )
    assert profile_with(client, token, "0.2.1")["x-tempa-cli-update"] == "outdated; latest=0.3.0"
    assert "x-tempa-cli-update" not in profile_with(client, token, "0.3.0")
    assert "x-tempa-cli-update" not in profile_with(client, token, None)  # a CLI from before TEMPA-114

    # The tenant raises its minimum through its settings (platform owner); the next answer says so.
    patch = client.patch("/v1/tenant/settings", json={"min_cli_version": "0.3.0"}, headers=OWNER)
    assert patch.status_code == 200, patch.text
    assert (patch.json()["platform"]["min_cli_version"], patch.json()["sources"]["min_cli_version"]) == (
        "0.3.0",
        "tenant",
    )
    assert "min_cli_version" in patch.json()["editable"]
    assert profile_with(client, token, "0.2.1")["x-tempa-cli-update"] == (
        "unsupported; minimum=0.3.0; latest=0.3.0"
    )
    bad = client.patch("/v1/tenant/settings", json={"min_cli_version": "0.3"}, headers=OWNER)
    assert bad.status_code == 422


def test_the_heartbeat_reports_the_tenant_minimum(
    client: TestClient,
    signing: Settings,  # noqa: F811 (the fixture)
    published: ConfigVersion,
    db: Session,
) -> None:
    signing.latest_cli_version = "0.3.0"
    client.patch("/v1/tenant/settings", json={"min_cli_version": "0.2.0"}, headers=OWNER)
    token = device_token(client, db, signing, DEV)
    beat = {"cli_version": "0.1.4", "harness": "claude-code", "harness_version": "2.1.302", "os": "darwin"}
    response = client.post("/v1/heartbeat", json=beat, headers=auth(token))
    assert response.status_code == 200, response.text
    assert (response.json()["min_cli_version"], response.json()["cli_status"]) == ("0.2.0", "unsupported")
    assert response.headers["X-Tempa-Cli-Update"] == "unsupported; minimum=0.2.0; latest=0.3.0"
