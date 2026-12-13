"""Signing key rotation the CLI can follow, and what a profile signature binds (TEMPA-237)."""

import base64
import json
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api.config import KeyEndorsement, Settings
from tempa_api.db.models import ConfigVersion
from tempa_api.profile import endorse
from tempa_api.profile.signing import SigningKey, endorse_key, verify_profile
from tests.auth_helpers import auth
from tests.test_signed_profiles import DATA_DEV, PUBLIC, TEST_KEY, device_token, get


def new_key(key_id: str) -> SigningKey:
    return SigningKey.from_seed(key_id, base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode())


def test_the_previous_key_vouches_for_the_new_one() -> None:
    previous = SigningKey.from_seed(TEST_KEY["key_id"], TEST_KEY["private_seed"])
    new = new_key("tempa-2026-11")
    endorsement = endorse_key(new.key_id, new.public_b64url, previous)
    assert endorsement["kind"] == "tempa-key-endorsement"
    assert endorsement["signature"]["key_id"] == TEST_KEY["key_id"]
    assert verify_profile(endorsement, PUBLIC)
    # Another public key under the same id is not vouched for.
    assert not verify_profile(endorsement | {"public_key": new_key("x").public_b64url}, PUBLIC)
    # A key cannot vouch for itself.
    assert not verify_profile(endorse_key(new.key_id, new.public_b64url, new), PUBLIC)


def test_discovery_publishes_the_endorsements(client: TestClient, settings: Settings) -> None:
    previous = SigningKey.from_seed(TEST_KEY["key_id"], TEST_KEY["private_seed"])
    new = new_key("tempa-2026-11")
    endorsement = endorse_key(new.key_id, new.public_b64url, previous)
    settings.signing_key_endorsements = [KeyEndorsement.model_validate(endorsement)]
    published = client.get("/.well-known/tempa.json").json()["key_endorsements"]
    assert published == [endorsement]


def test_discovery_without_a_rotation_has_none(client: TestClient) -> None:
    assert client.get("/.well-known/tempa.json").json()["key_endorsements"] == []


def test_the_endorse_tool_prints_an_endorsement_and_needs_its_seeds(
    capsys: pytest.CaptureFixture[str],
) -> None:
    new_seed = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    env = {
        "TEMPA_ENDORSE_PREVIOUS_KEY_ID": TEST_KEY["key_id"],
        "TEMPA_ENDORSE_PREVIOUS_SEED": TEST_KEY["private_seed"],
        "TEMPA_ENDORSE_NEW_KEY_ID": "tempa-2026-11",
        "TEMPA_ENDORSE_NEW_SEED": new_seed,
    }
    assert endorse.main(env) == 0
    out = capsys.readouterr().out
    assert new_seed not in out and TEST_KEY["private_seed"] not in out
    printed = json.loads(out)
    assert printed["key_id"] == "tempa-2026-11"
    assert verify_profile(printed, PUBLIC)
    assert endorse.main({}) == 2


def test_a_profile_signature_binds_its_tenant_and_repo(
    client: TestClient, settings: Settings, published: ConfigVersion, db: Session
) -> None:
    settings.signing_private_key = TEST_KEY["private_seed"]
    settings.signing_key_id = TEST_KEY["key_id"]
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    token = device_token(client, db, settings, DATA_DEV)
    profile = get(client, token, repo="git@github.com:Devleaps/shop.git").json()
    assert verify_profile(profile, PUBLIC)
    assert profile["tenant"]["id"] == "devleaps"
    assert profile["repo"] == "github.com/devleaps/shop"
    assert not verify_profile(profile | {"tenant": {**profile["tenant"], "id": "initech"}}, PUBLIC)
    assert not verify_profile(profile | {"repo": "github.com/devleaps/other"}, PUBLIC)
    assert client.get("/v1/profile", headers=auth(token), params={"harness": "nope"}).status_code == 422
