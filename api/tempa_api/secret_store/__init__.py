"""Envelope encryption for tenant secrets (TEMPA-053).

Every secret value gets its own random 256-bit **data key** (DEK) and is encrypted with AES-256-GCM. The data
key is then **wrapped** (encrypted, AES-256-GCM again) by the installation's **key-encryption key** (KEK) and
stored next to the ciphertext with the KEK's id; the database never holds a value or a data key in the clear.

Both encryptions bind the tenant and the secret's name as additional authenticated data (AAD): a ciphertext
or wrapped key copied to another tenant's row, or to another name, no longer decrypts. Anything that does not
decrypt (wrong or missing KEK, tampered row) raises `Undecryptable`; callers treat it as "no secret" and never
fall back to anything in plaintext.

KEK providers are pluggable (`KekProvider`):

- `local` (now): the KEK is 32 bytes from `TEMPA_SECRETS_KEK` (base64, from the vault). Rotation: the new key
  in `TEMPA_SECRETS_KEK`, the old one in `TEMPA_SECRETS_KEK_PREVIOUS`; values stay readable, new and replaced
  secrets use the new key, and `python -m tempa_api.secret_store rewrap` re-wraps the rest (only the data keys
  change, the value ciphertexts do not).
- Scaleway Key Manager (later, not implemented): `wrap` and `unwrap` become Key Manager `encrypt`/`decrypt`
  calls on a key the API's IAM application may use but never export; the key id is the Key Manager key id
  (with its rotation version). Nothing else changes: rows record the `kek_id` they were wrapped with.

Uses the `cryptography` package (OpenSSL's AES-GCM); nothing here is hand-rolled beyond the record layout.
"""

import base64
import binascii
import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tempa_api.config import Settings

VERSION = b"\x01"
"""Layout of a sealed value and a wrapped key: version byte, 12-byte nonce, AES-GCM ciphertext with tag."""
NONCE_BYTES = 12
KEY_BYTES = 32


class Undecryptable(Exception):
    """A secret that cannot be decrypted: unknown or wrong KEK, or a changed row. Never carries a value."""


class InvalidKek(ValueError):
    """A configured KEK that is not 32 bytes of base64. The message names the variable, never the value."""


class KekProvider(Protocol):
    """Wraps and unwraps data keys. `active_id` names the key new wraps use."""

    name: str

    @property
    def active_id(self) -> str: ...

    def wrap(self, data_key: bytes, aad: bytes) -> tuple[str, bytes]:
        """The data key wrapped by the active KEK, and that KEK's id."""

    def unwrap(self, kek_id: str, wrapped: bytes, aad: bytes) -> bytes:
        """The data key; `Undecryptable` for an unknown KEK id or anything that does not authenticate."""


def kek_id_of(key: bytes) -> str:
    """A stable, non-secret id for a local KEK: a domain-separated hash prefix (the key cannot be derived)."""
    return "local-" + hashlib.sha256(b"tempa-secrets-kek-id\x00" + key).hexdigest()[:16]


def parse_kek(value: str, variable: str) -> bytes:
    """32 bytes from base64 (standard or url-safe, padding optional)."""
    text = value.strip()
    padded = text + "=" * (-len(text) % 4)
    try:
        key = base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=True)
    except (binascii.Error, ValueError):
        raise InvalidKek(f"{variable} is not base64") from None
    if len(key) != KEY_BYTES:
        raise InvalidKek(f"{variable} must be {KEY_BYTES} bytes (openssl rand -base64 32)")
    return key


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return VERSION + nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, sealed: bytes, aad: bytes) -> bytes:
    if len(sealed) < 1 + NONCE_BYTES + 16 or sealed[:1] != VERSION:
        raise Undecryptable("unknown record layout")
    nonce, body = sealed[1 : 1 + NONCE_BYTES], sealed[1 + NONCE_BYTES :]
    try:
        return AESGCM(key).decrypt(nonce, body, aad)
    except InvalidTag:
        raise Undecryptable("does not authenticate") from None


class LocalKek:
    """KEKs from the environment: the active one and, during a rotation, the previous one."""

    name = "local"

    def __init__(self, active: bytes, previous: bytes | None = None) -> None:
        self._active = kek_id_of(active)
        self._keys: dict[str, bytes] = {self._active: active}
        if previous is not None and kek_id_of(previous) != self._active:
            self._keys[kek_id_of(previous)] = previous

    @property
    def active_id(self) -> str:
        return self._active

    @property
    def known_ids(self) -> tuple[str, ...]:
        return tuple(self._keys)

    def wrap(self, data_key: bytes, aad: bytes) -> tuple[str, bytes]:
        return self._active, _seal(self._keys[self._active], data_key, b"tempa-dek\x00" + aad)

    def unwrap(self, kek_id: str, wrapped: bytes, aad: bytes) -> bytes:
        key = self._keys.get(kek_id)
        if key is None:
            raise Undecryptable(f"unknown KEK {kek_id}")
        return _open(key, wrapped, b"tempa-dek\x00" + aad)

    def __repr__(self) -> str:  # never the keys
        return f"LocalKek(active={self._active!r}, known={list(self._keys)!r})"


def kek_provider(settings: Settings) -> KekProvider | None:
    """The configured KEK provider, or None when the store is off (no KEK). Raises `InvalidKek` for a KEK that
    is set but malformed: tempa-api must not start half-configured (main.py checks at startup)."""
    if settings.secrets_kek is None or not settings.secrets_kek.get_secret_value().strip():
        return None
    active = parse_kek(settings.secrets_kek.get_secret_value(), "TEMPA_SECRETS_KEK")
    previous = None
    if settings.secrets_kek_previous is not None and settings.secrets_kek_previous.get_secret_value().strip():
        previous = parse_kek(settings.secrets_kek_previous.get_secret_value(), "TEMPA_SECRETS_KEK_PREVIOUS")
    return LocalKek(active, previous)


def aad_for(tenant_id: str, name: str) -> bytes:
    """Binds a secret to its tenant and name."""
    return b"tempa-secret/v1\x00" + tenant_id.encode() + b"\x00" + name.encode()


@dataclass(frozen=True)
class Sealed:
    ciphertext: bytes
    wrapped_key: bytes
    kek_id: str

    def __repr__(self) -> str:  # no bytes in logs or tracebacks
        return f"Sealed(kek_id={self.kek_id!r})"


def seal(kek: KekProvider, plaintext: bytes, aad: bytes) -> Sealed:
    """Encrypt `plaintext` under a fresh data key and wrap that key with the active KEK."""
    data_key = AESGCM.generate_key(bit_length=256)
    kek_id, wrapped = kek.wrap(data_key, aad)
    return Sealed(_seal(data_key, plaintext, aad), wrapped, kek_id)


def unseal(kek: KekProvider, sealed: Sealed, aad: bytes) -> bytes:
    """The plaintext; `Undecryptable` when anything does not authenticate."""
    return _open(kek.unwrap(sealed.kek_id, sealed.wrapped_key, aad), sealed.ciphertext, aad)


def rewrap(kek: KekProvider, sealed: Sealed, aad: bytes) -> Sealed:
    """The same ciphertext with its data key wrapped by the active KEK (after a rotation)."""
    data_key = kek.unwrap(sealed.kek_id, sealed.wrapped_key, aad)
    kek_id, wrapped = kek.wrap(data_key, aad)
    return Sealed(sealed.ciphertext, wrapped, kek_id)


def describe(kek: KekProvider | None) -> Mapping[str, object]:
    """What the API may say about the store: whether it is on, the provider and the active KEK id."""
    if kek is None:
        return {"enabled": False, "provider": None, "kek_id": None}
    return {"enabled": True, "provider": kek.name, "kek_id": kek.active_id}
