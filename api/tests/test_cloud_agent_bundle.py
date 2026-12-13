"""GET /v1/cloud-agent/bundle: the Copilot cloud agent's bundle, signed by the control plane (TEMPA-226)."""

import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion
from tempa_api.profile.cloud_agent import BUNDLE_KIND, NoPolicyModule, cloud_agent_bundle
from tempa_api.profile.signing import verify_profile
from tempa_config import wasm
from tests.auth_helpers import auth
from tests.test_signed_profiles import DATA_DEV, EXAMPLES, PUBLIC, TEST_KEY, device_token

needs_opa = pytest.mark.skipif(wasm.opa_binary() is None, reason="opa is not installed (CI installs it)")
REPO = "git@github.com:Devleaps/shop.git"


@pytest.fixture
def keyed(settings: Settings) -> Settings:
    settings.signing_private_key = TEST_KEY["private_seed"]
    settings.signing_key_id = TEST_KEY["key_id"]
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    return settings


def test_the_bundle_carries_only_the_policies() -> None:
    profile = json.loads((EXAMPLES / "signed-profile.json").read_text())
    profile["policies"]["wasm"] = {
        "sha256": "a" * 64,
        "size": 1,
        "abi": "1.3",
        "opa": "1.0.0",
        "entrypoints": ["universal/decisions"],
    }
    bundle = cloud_agent_bundle(profile, "0.2.0", datetime(2026, 11, 7, 12, tzinfo=UTC))
    assert bundle["kind"] == BUNDLE_KIND
    assert bundle["generated_at"] == "2026-11-07T12:00:00Z"
    assert bundle["repo"] == profile["repo"]
    assert bundle["tenant"] == {"id": profile["tenant"]["id"], "name": profile["tenant"]["name"]}
    assert set(bundle) == {
        "kind", "format", "generated_at", "cli_version", "tenant", "node", "repo", "profile_version",
        "policies", "offline",
    }  # fmt: skip
    for personal in ("user", "mcp", "standards", "skills", "permissions"):
        assert personal not in bundle


def test_a_profile_without_a_module_has_no_bundle() -> None:
    profile = json.loads((EXAMPLES / "signed-profile.json").read_text())
    profile["policies"]["wasm"] = None
    with pytest.raises(NoPolicyModule):
        cloud_agent_bundle(profile, "0.2.0", datetime.now(UTC))


def test_needs_a_token(client: TestClient) -> None:
    assert client.get("/v1/cloud-agent/bundle", params={"repo": REPO}).status_code == 401


def test_refuses_a_cli_version_that_is_not_a_version(
    client: TestClient, keyed: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, keyed, DATA_DEV)
    response = client.get(
        "/v1/cloud-agent/bundle", headers=auth(token), params={"repo": REPO, "cli_version": "1.0\n<x>"}
    )
    assert response.status_code == 422


@needs_opa
def test_the_bundle_is_signed_and_bound_to_tenant_and_repo(
    client: TestClient, keyed: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, keyed, DATA_DEV)
    response = client.get(
        "/v1/cloud-agent/bundle", headers=auth(token), params={"repo": REPO, "cli_version": "0.2.0"}
    )
    assert response.status_code == 200, response.text
    bundle = response.json()
    assert verify_profile(bundle, PUBLIC)
    assert bundle["signature"]["key_id"] == TEST_KEY["key_id"]
    assert bundle["kind"] == BUNDLE_KIND
    assert bundle["tenant"]["id"] == "devleaps"
    assert bundle["repo"] == "github.com/devleaps/shop"
    assert bundle["cli_version"] == "0.2.0"
    profile = client.get(
        "/v1/profile", headers=auth(token), params={"harness": "copilot", "repo": REPO}
    ).json()
    assert bundle["policies"]["bundles"] == [b["name"] for b in profile["policies"]["bundles"]]
    assert bundle["policies"]["wasm"] == profile["policies"]["wasm"]
    assert bundle["profile_version"] == profile["version"]
    # An edit, such as an offline default of allow, breaks the signature.
    bundle["offline"]["default_decision"] = "allow"
    assert not verify_profile(bundle, PUBLIC)


def test_needs_a_signing_key(
    client: TestClient, settings: Settings, published: ConfigVersion, db: Session
) -> None:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    token = device_token(client, db, settings, DATA_DEV)
    response = client.get("/v1/cloud-agent/bundle", headers=auth(token), params={"repo": REPO})
    assert response.status_code == 503
