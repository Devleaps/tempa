"""The licence file (TEMPA-323, docs/licence.md): signed with Ed25519, checked offline, per module.

Every licence here is signed with a throwaway key generated in the test; the real signing key is Devleaps'
and never in this repository.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from tempa_api.licence import (
    PUBLIC_KEYS,
    Check,
    LicenceError,
    LicencePayload,
    check,
    issue,
    verify,
)
from tempa_api.licence.__main__ import main
from tempa_api.profile.signing import b64url, unb64url

NOW = datetime.now(UTC).replace(microsecond=0)
KEY_ID = "test-not-a-real-key"


def public(key: Ed25519PrivateKey) -> str:
    return b64url(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


@pytest.fixture
def key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


@pytest.fixture
def keys(key: Ed25519PrivateKey) -> dict[str, str]:
    return {KEY_ID: public(key)}


def payload(**changes: object) -> LicencePayload:
    fields: dict[str, object] = {
        "licence_id": "lic-test-0001",
        "customer": "Example BV",
        "modules": ("evidence",),
        "developers": 50,
        "not_before": NOW - timedelta(days=10),
        "expires": NOW + timedelta(days=100),
        "grace_days": 30,
    }
    return LicencePayload.model_validate(fields | changes)


def test_the_core_ships_no_private_key_and_only_public_keys() -> None:
    for value in PUBLIC_KEYS.values():
        assert len(unb64url(value)) == 32


def test_the_image_carries_devleaps_licence_key() -> None:
    # Without a key no licence is valid (TEMPA-323); each one must load as an Ed25519 public key.
    assert "devleaps-2027" in PUBLIC_KEYS
    for value in PUBLIC_KEYS.values():
        Ed25519PublicKey.from_public_bytes(unb64url(value))


def test_a_valid_licence_verifies(key: Ed25519PrivateKey, keys: dict[str, str]) -> None:
    licence = verify(issue(key, KEY_ID, payload()), keys)
    assert licence.key_id == KEY_ID
    assert licence.payload.customer == "Example BV" and licence.payload.modules == ("evidence",)
    found = check(issue(key, KEY_ID, payload()), keys, NOW)
    assert found.state(NOW) == "valid"
    assert found.module_state("evidence", NOW) == "active"
    assert found.notice(NOW) is None


def test_a_tampered_licence_is_refused(key: Ed25519PrivateKey, keys: dict[str, str]) -> None:
    header, body, signature = issue(key, KEY_ID, payload()).split(".")
    changed = json.loads(unb64url(body)) | {"developers": 5000}
    tampered = f"{header}.{b64url(json.dumps(changed).encode())}.{signature}"
    with pytest.raises(LicenceError, match="signature does not verify"):
        verify(tampered, keys)
    found = check(tampered, keys, NOW)
    assert found.state(NOW) == "invalid" and found.module_state("evidence", NOW) == "inactive"
    assert "signature" in (found.notice(NOW) or "")


def test_a_licence_signed_with_another_key_is_refused(keys: dict[str, str]) -> None:
    other = Ed25519PrivateKey.generate()
    with pytest.raises(LicenceError, match="signature does not verify"):
        verify(issue(other, KEY_ID, payload()), keys)


def test_an_unknown_key_id_is_refused(key: Ed25519PrivateKey, keys: dict[str, str]) -> None:
    with pytest.raises(LicenceError, match="key 'test-other-key'"):
        verify(issue(key, "test-other-key", payload()), keys)


@pytest.mark.parametrize("token", ["", "a.b", "not.a.licence", "e30.e30.e30"])
def test_garbage_is_refused(token: str, keys: dict[str, str]) -> None:
    with pytest.raises(LicenceError):
        verify(token, keys)


def test_a_licence_that_is_not_yet_valid_keeps_its_modules_inactive(
    key: Ed25519PrivateKey, keys: dict[str, str]
) -> None:
    found = check(issue(key, KEY_ID, payload(not_before=NOW + timedelta(days=3))), keys, NOW)
    assert found.state(NOW) == "not_yet_valid"
    assert found.module_state("evidence", NOW) == "inactive"
    assert "is valid from" in found.reason("evidence", NOW)


def test_an_expired_licence_in_its_grace_keeps_its_modules_active(
    key: Ed25519PrivateKey, keys: dict[str, str]
) -> None:
    found = check(issue(key, KEY_ID, payload(expires=NOW - timedelta(days=5))), keys, NOW)
    assert found.state(NOW) == "grace"
    assert found.module_state("evidence", NOW) == "grace"
    assert "turn read-only on" in (found.notice(NOW) or "")


def test_after_the_grace_its_modules_turn_read_only(key: Ed25519PrivateKey, keys: dict[str, str]) -> None:
    found = check(issue(key, KEY_ID, payload(expires=NOW - timedelta(days=31))), keys, NOW)
    assert found.state(NOW) == "expired"
    assert found.module_state("evidence", NOW) == "read_only"
    assert "grace period ended" in found.reason("evidence", NOW)
    assert "read-only" in (found.notice(NOW) or "")


def test_a_module_the_licence_does_not_list_stays_inactive(
    key: Ed25519PrivateKey, keys: dict[str, str]
) -> None:
    found = check(issue(key, KEY_ID, payload()), keys, NOW)
    assert found.module_state("dashboards", NOW) == "inactive"
    assert "does not include the module dashboards" in found.reason("dashboards", NOW)


def test_without_a_licence_a_module_that_needs_one_is_inactive() -> None:
    found = check(None, {}, NOW)
    assert found.state(NOW) == "none"
    assert found.module_state("evidence", NOW) == "inactive"
    assert "no licence is installed" in found.reason("evidence", NOW)
    assert found.notice(NOW) is None


def test_a_module_that_needs_no_licence_is_always_active() -> None:
    assert Check().module_state(None, NOW) == "active"


@pytest.mark.parametrize(("days", "notice"), [(31, False), (30, True), (1, True)])
def test_platform_owners_are_told_30_days_before_expiry(
    key: Ed25519PrivateKey, keys: dict[str, str], days: int, notice: bool
) -> None:
    found = check(issue(key, KEY_ID, payload(expires=NOW + timedelta(days=days))), keys, NOW)
    assert (found.notice(NOW) is not None) is notice


def test_the_public_answer_holds_no_customer_or_licence(key: Ed25519PrivateKey, keys: dict[str, str]) -> None:
    token = issue(key, KEY_ID, payload())
    answer = json.dumps(check(token, keys, NOW).public_json(NOW))
    assert "Example BV" not in answer and "lic-test-0001" not in answer and token not in answer


def test_a_payload_needs_a_time_zone() -> None:
    with pytest.raises(ValueError, match="time zone"):
        payload(expires=datetime(2030, 1, 1))  # noqa: DTZ001


# --- the command line ------------------------------------------------------------------------------------


def test_issue_and_verify_on_the_command_line(
    key: Ed25519PrivateKey, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pem = tmp_path / "test-key.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    out = tmp_path / "example.licence"
    start = (NOW - timedelta(days=1)).date().isoformat()
    end = (NOW + timedelta(days=365)).date().isoformat()
    issued = main(
        ["issue", "--key", str(pem), "--key-id", KEY_ID, "--licence-id", "lic-cli",
         "--customer", "Example BV", "--module", "evidence", "--developers", "10",
         "--not-before", start, "--expires", end, "--out", str(out)]
    )  # fmt: skip
    assert issued == 0 and out.exists()
    assert main(["public-key", "--key", str(pem)]) == 0
    printed = capsys.readouterr().out.strip().splitlines()[-1]
    assert printed == public(key)
    assert main(["verify", str(out)]) == 1  # not signed with a key this image knows
    assert main(["verify", str(out), "--public-key", f"{KEY_ID}={printed}"]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["state"] == "valid" and verified["modules"] == ["evidence"]


def test_issue_refuses_an_expiry_before_the_start(key: Ed25519PrivateKey, tmp_path: Path) -> None:
    pem = tmp_path / "test-key.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    code = main(
        ["issue", "--key", str(pem), "--key-id", KEY_ID, "--licence-id", "x", "--customer", "Example BV",
         "--module", "evidence", "--not-before", "2030-01-02", "--expires", "2030-01-01"]
    )  # fmt: skip
    assert code == 2
