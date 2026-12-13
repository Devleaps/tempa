"""Ed25519 profile signatures.

The signature covers the canonical JSON of the profile without its `signature` field: keys sorted, no
whitespace, UTF-8, non-ASCII characters unescaped (Python `json.dumps(sort_keys=True, separators=(",", ":"),
ensure_ascii=False)`, the same as `JSON.stringify` with sorted keys in the CLI). The value is base64url
without padding. `schema/examples/signed-profile.json` is a cross-language fixture for it.
"""

import base64
import json
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@dataclass(frozen=True)
class SigningKey:
    key_id: str
    private: Ed25519PrivateKey

    @classmethod
    def from_seed(cls, key_id: str, seed_b64url: str) -> "SigningKey":
        return cls(key_id, Ed25519PrivateKey.from_private_bytes(unb64url(seed_b64url)))

    @property
    def public_b64url(self) -> str:
        raw = self.private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return b64url(raw)


def sign_profile(profile: dict[str, Any], key: SigningKey) -> dict[str, Any]:
    """Return a copy of the profile with its signature."""
    body = {k: v for k, v in profile.items() if k != "signature"}
    signature = key.private.sign(canonical_json(body))
    return body | {"signature": {"alg": "Ed25519", "key_id": key.key_id, "value": b64url(signature)}}


ENDORSEMENT_KIND = "tempa-key-endorsement"


def endorse_key(new_key_id: str, new_public_key: str, by: SigningKey) -> dict[str, Any]:
    """The previous key vouching for a new one (TEMPA-237): signed like a profile, so the CLI checks it with
    the same code. `kind` keeps it from passing as a profile or a bundle."""
    body = {"kind": ENDORSEMENT_KIND, "key_id": new_key_id, "public_key": new_public_key}
    return sign_profile(body, by)


def verify_profile(profile: dict[str, Any], public_keys: dict[str, str]) -> bool:
    """`public_keys` maps key id to the raw public key in base64url."""
    signature = profile.get("signature") or {}
    public = public_keys.get(signature.get("key_id", ""))
    if signature.get("alg") != "Ed25519" or public is None:
        return False
    body = {k: v for k, v in profile.items() if k != "signature"}
    try:
        Ed25519PublicKey.from_public_bytes(unb64url(public)).verify(
            unb64url(signature["value"]), canonical_json(body)
        )
    except (InvalidSignature, ValueError, KeyError):
        return False
    return True
