"""Signed profiles and GET /v1/profile (TEMPA-009)."""

import json
import uuid
from datetime import datetime
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, Profile, User
from tempa_api.profile.signing import SigningKey, sign_profile, verify_profile
from tests.auth_helpers import auth, entra_token

EXAMPLES = Path(__file__).parents[2] / "schema" / "examples"
TEST_KEY = json.loads((EXAMPLES / "signing-test-key.json").read_text())
PUBLIC = {TEST_KEY["key_id"]: TEST_KEY["public_key"]}
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
LEAD = entra_token("lead@example.com", ["grp-platform", "grp-platform-leads"])
DATA_DEV = entra_token("data@example.com", ["grp-data"])


# --- signing --------------------------------------------------------------------------------------------


def test_cross_language_fixture_verifies() -> None:
    signed = json.loads((EXAMPLES / "signed-profile.json").read_text())
    assert verify_profile(signed, PUBLIC)


def test_signing_is_deterministic_and_matches_the_fixture() -> None:
    signed = json.loads((EXAMPLES / "signed-profile.json").read_text())
    key = SigningKey.from_seed(TEST_KEY["key_id"], TEST_KEY["private_seed"])
    assert sign_profile(signed, key)["signature"] == signed["signature"]


@pytest.mark.parametrize(
    "tamper",
    [
        lambda p: p["policies"]["bundles"].clear(),
        lambda p: p.update(expires_at="2099-01-01T00:00:00Z"),
        lambda p: p["signature"].update(key_id="other"),
        lambda p: p["signature"].update(value=p["signature"]["value"][:-4] + "AAAA"),
        lambda p: p["signature"].update(alg="none"),
        lambda p: p.pop("signature"),
    ],
)
def test_tampered_profiles_fail(tamper) -> None:  # type: ignore[no-untyped-def]
    signed = json.loads((EXAMPLES / "signed-profile.json").read_text())
    tamper(signed)
    assert not verify_profile(signed, PUBLIC)


# --- GET /v1/profile ----------------------------------------------------------------------------------------


@pytest.fixture
def signing(settings: Settings) -> Settings:
    settings.signing_private_key = TEST_KEY["private_seed"]
    settings.signing_key_id = TEST_KEY["key_id"]
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    return settings


def device_token(client: TestClient, db: Session, settings: Settings, entra: str) -> str:
    """Log the user in once through Entra (syncs roles and default team), then act as a CLI device."""
    me = client.get("/v1/me", headers=auth(entra)).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    device = Device(user_id=user.id, name="laptop")
    db.add(device)
    db.commit()
    return issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id="devleaps")


def get(client: TestClient, token: str, **params: str) -> httpx2.Response:
    return client.get("/v1/profile", headers=auth(token), params={"harness": "claude-code", **params})


def test_profile_for_a_registered_repo(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, signing, LEAD)  # a member of team-platform (TEMPA-215)
    response = get(client, token, repo="git@github.com:Devleaps/shop.git")
    assert response.status_code == 200, response.text
    assert response.headers["X-Tempa-Node"] == "team-platform"
    assert response.headers["X-Tempa-Matched-By"] == "repo"
    profile = response.json()
    assert verify_profile(profile, PUBLIC)
    assert profile["node"]["path"] == "devleaps.opco-nl.dept-delivery.team-platform"
    assert profile["repo"] == "github.com/devleaps/shop"
    assert profile["version"] == "fixture1"
    assert [b["name"] for b in profile["policies"]["bundles"]] == ["universal", "python_uv"]


def test_unknown_repo_uses_the_default_team(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, signing, DATA_DEV)
    response = get(client, token, repo="https://github.com/someone/else")
    assert response.headers["X-Tempa-Node"] == "team-data"
    assert response.headers["X-Tempa-Matched-By"] == "default_team"
    outside_git = get(client, token)
    assert outside_git.headers["X-Tempa-Node"] == "team-data"
    assert outside_git.json()["repo"] is None


def test_validity_from_tenant_settings(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    profile = get(client, device_token(client, db, signing, DATA_DEV)).json()
    issued = datetime.fromisoformat(profile["issued_at"])
    expires = datetime.fromisoformat(profile["expires_at"])
    assert (expires - issued).days == 7  # profile_ttl: 7d in the fixture tenant.yaml


def test_profiles_are_cached_per_user_repo_version_and_harness(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, signing, DATA_DEV)
    first = get(client, token, repo="github.com/devleaps/shop").json()
    second = get(client, token, repo="https://github.com/Devleaps/shop.git").json()
    get(client, token, repo="github.com/devleaps/shop", harness="codex")
    get(client, token)
    rows = db.scalars(select(Profile.repo).order_by(Profile.harness, Profile.repo)).all()
    assert rows == ["", "github.com/devleaps/shop", "github.com/devleaps/shop"]
    stamped = ("issued_at", "expires_at", "signature")
    assert {k: v for k, v in first.items() if k not in stamped} == {
        k: v for k, v in second.items() if k not in stamped
    }
    assert verify_profile(second, PUBLIC)


@pytest.mark.parametrize("harness", ["claude-code", "codex", "gemini-cli", "copilot"])
def test_every_harness_in_the_event_schema_gets_a_profile(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session, harness: str
) -> None:
    token = device_token(client, db, signing, DATA_DEV)
    response = get(client, token, harness=harness)
    assert response.status_code == 200
    assert verify_profile(response.json(), PUBLIC)


def test_kill_list_change_reaches_the_next_sync(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, signing, DATA_DEV)
    assert [s["name"] for s in get(client, token).json()["skills"]] == ["tdd-workflow"]
    client.post(
        "/v1/kill-list", json={"kind": "skill", "name": "tdd-workflow", "reason": "x"}, headers=auth(OWNER)
    )
    assert get(client, token).json()["skills"] == []


def test_role_change_drops_the_users_cache(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, signing, DATA_DEV)
    get(client, token)
    assert db.scalar(select(func.count()).select_from(Profile)) == 1
    client.get("/v1/me", headers=auth(entra_token("data@example.com", ["grp-platform"])))
    assert db.scalar(select(func.count()).select_from(Profile)) == 0
    assert get(client, token).headers["X-Tempa-Node"] == "team-platform"


def test_discovery_publishes_the_signing_key(client: TestClient, signing: Settings) -> None:
    keys = client.get("/.well-known/tempa.json").json()["signing_keys"]
    assert keys == [{"key_id": "test-key", "alg": "Ed25519", "public_key": TEST_KEY["public_key"]}]


def test_errors(client: TestClient, settings: Settings, db: Session) -> None:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    token = device_token(client, db, settings, DATA_DEV)
    assert get(client, token).status_code == 503  # no config published
    assert client.get("/v1/profile", params={"harness": "claude-code"}).status_code == 401
    assert get(client, token, harness="emacs").status_code == 422


def test_needs_a_signing_key(
    client: TestClient, settings: Settings, published: ConfigVersion, db: Session
) -> None:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    response = get(client, device_token(client, db, settings, DATA_DEV))
    assert response.status_code == 503
    assert "SIGNING" in response.json()["detail"]


# --- admin view ---------------------------------------------------------------------------------------------


def test_effective_profile_with_why(client: TestClient, published: ConfigVersion) -> None:
    response = client.get("/v1/nodes/team-platform/effective", headers=auth(LEAD))
    assert response.status_code == 200, response.text
    profile = response.json()["profile"]
    whys = {s["name"]: s["why"] for s in profile["standards"]}
    assert whys["security-basics"] == {
        "node": "devleaps.opco-nl",
        "mode": "extendable",
        "version": "fixture1",
    }
    assert profile["signature"] is None
    sources = response.json()["sources"]
    assert sources["standards"]["security-basics"] == "standards/security-basics.md"
    assert sources["commands"]["review"] == "commands/review.md"
    assert sources["mcp"]["company-docs"] == "mcp/company-docs.yaml"
    assert sources["nodes"]["devleaps.opco-nl"] == "nodes/opco-nl/node.yaml"
    assert sources["nodes"]["devleaps"] == "tenant.yaml"
    assert set(sources["policies"]) == {b["name"] for b in profile["policies"]["bundles"]}
    coverage = response.json()["coverage"]
    assert [h["id"] for h in coverage["harnesses"]] == [
        "claude-code",
        "codex",
        "gemini-cli",
        "copilot",
        "antigravity",
    ]
    standard = next(i for i in coverage["items"] if i["name"] == "security-basics")
    assert standard["harnesses"]["claude-code"]["level"] == "enforced"
    assert standard["harnesses"]["codex"]["rule"] == "standards-within-size-cap"
    assert client.get("/v1/nodes/team-data/effective", headers=auth(LEAD)).status_code == 403
    assert client.get("/v1/nodes/nope/effective", headers=auth(OWNER)).status_code == 404
