"""A valid licence for tests (TEMPA-323): signed with a throwaway key generated here, which the test puts in
the image's key map. The real signing key is Devleaps' and never in this repository."""

from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tempa_api import licence
from tempa_api.licence import LicencePayload, issue
from tempa_api.profile.signing import b64url

KEY_ID = "test-not-a-real-key"


def throwaway_licence(monkeypatch: pytest.MonkeyPatch, *modules: str, expires_in_days: int = 365) -> str:
    """A licence for these modules that this tempa-api accepts while the test runs."""
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(licence, "PUBLIC_KEYS", {KEY_ID: b64url(raw)})
    now = datetime.now(UTC)
    payload = LicencePayload(
        licence_id="lic-test",
        customer="Example BV",
        modules=modules,
        developers=10,
        not_before=now - timedelta(days=1),
        expires=now + timedelta(days=expires_in_days),
        grace_days=30,
    )
    return issue(key, KEY_ID, payload)
