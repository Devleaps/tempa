"""A tenant's secrets for a move to another installation (TEMPA-337).

The tenant export (`lifecycle.export_tenant`) never holds a secret's value: the values are encrypted with
data keys that only this installation's KEK unwraps, and a GDPR export must not carry them. A move needs
them, so they travel in a second file, the **secrets file**, that only the person who chose its passphrase
opens:

- `seal_secrets` decrypts the tenant's secrets with this installation's KEK and encrypts them, as one JSON
  document, with AES-256-GCM under a key derived from the passphrase with scrypt (a random salt per file;
  N = 2^15, r = 8, p = 1). The tenant id is bound as additional authenticated data: the file opens for that
  tenant only, and any change to it fails the tag.
- `open_secrets` is the other side, on the target installation: the import (`tenant_restore.import_tenant`)
  then encrypts each value again with the target's own KEK (`secret_store.seal`), bound to the tenant and the
  secret's name as every stored secret is.

Why a passphrase and not the target's public key: the operator of a self-hosted installation can move a tenant
with two files and one phrase they pass on out of band (a password manager), without a key exchange between
installations that may never reach each other. The phrase is at least 16 characters, is never stored or
logged, and is not accepted through the MCP server (it would pass through a model's context).
"""

import base64
import binascii
import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from tempa_api.db.models import TenantSecret
from tempa_api.secret_store import KekProvider, Sealed, Undecryptable, aad_for, unseal
from tempa_api.services.lifecycle import Refused

FORMAT = "tempa.tenant-secrets"
VERSION = 1
MIN_PASSPHRASE = 16
MAX_PASSPHRASE = 1024
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
MAX_SCRYPT_N = 2**20
"""What a file may ask for (memory is 128 * N * r bytes): a file never makes the importer spend more."""


def check_passphrase(passphrase: str) -> bytes:
    """The passphrase as bytes, or Refused when it is too short or too long."""
    if not MIN_PASSPHRASE <= len(passphrase) <= MAX_PASSPHRASE:
        raise Refused(f"the passphrase must be {MIN_PASSPHRASE} to {MAX_PASSPHRASE} characters")
    return passphrase.encode()


def _aad(tenant_id: str) -> bytes:
    return b"tempa-tenant-secrets/v1\x00" + tenant_id.encode()


def _derive(passphrase: bytes, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def seal_secrets(session: Session, kek: KekProvider, tenant_id: str, passphrase: str) -> dict[str, Any]:
    """The tenant's secrets file. `session` works in the tenant. Refused when a secret does not decrypt with
    this installation's KEK (nothing would arrive for it)."""
    check_passphrase(passphrase)
    rows = session.scalars(
        select(TenantSecret)
        .options(undefer(TenantSecret.ciphertext), undefer(TenantSecret.wrapped_key))
        .where(TenantSecret.tenant_id == tenant_id)
        .order_by(TenantSecret.name)
    ).all()
    values: dict[str, bytes] = {}
    for row in rows:
        try:
            values[row.name] = unseal(
                kek, Sealed(row.ciphertext, row.wrapped_key, row.kek_id), aad_for(tenant_id, row.name)
            )
        except Undecryptable:
            raise Refused(
                f"secret {row.name!r} does not decrypt with this installation's KEK: set it again or delete "
                "it"
            ) from None
    return seal_values(values, tenant_id, passphrase)


def seal_values(values: Mapping[str, bytes], tenant_id: str, passphrase: str) -> dict[str, Any]:
    """The secrets file of `values` (name to value) for `tenant_id`, sealed with `passphrase`. Pure apart
    from the random salt and nonce."""
    key_material = check_passphrase(passphrase)
    items = [{"name": name, "value": _b64(value)} for name, value in sorted(values.items())]
    salt, nonce = os.urandom(16), os.urandom(12)
    plaintext = json.dumps({"secrets": items}, separators=(",", ":")).encode()
    sealed = AESGCM(_derive(key_material, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)).encrypt(
        nonce, plaintext, _aad(tenant_id)
    )
    return {
        "format": FORMAT,
        "version": VERSION,
        "tenant": tenant_id,
        "exported_at": datetime.now(UTC).isoformat(),
        "count": len(items),
        "names": [item["name"] for item in items],
        "kdf": {"name": "scrypt", "salt": _b64(salt), "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
        "cipher": "AES-256-GCM",
        "nonce": _b64(nonce),
        "ciphertext": _b64(sealed),
    }


def _decode(value: Any, what: str) -> bytes:
    try:
        return base64.b64decode(str(value), validate=True)
    except (binascii.Error, ValueError):
        raise Refused(f"the secrets file's {what} is not base64") from None


def _kdf(document: Mapping[str, Any]) -> tuple[bytes, int, int, int]:
    kdf = document.get("kdf")
    if not isinstance(kdf, dict) or kdf.get("name") != "scrypt":
        raise Refused("the secrets file names no scrypt key derivation")
    n, r, p = kdf.get("n"), kdf.get("r"), kdf.get("p")
    if not all(isinstance(v, int) for v in (n, r, p)):
        raise Refused("the secrets file's scrypt parameters are not numbers")
    assert isinstance(n, int) and isinstance(r, int) and isinstance(p, int)
    if not (2 <= n <= MAX_SCRYPT_N and n & (n - 1) == 0 and 1 <= r <= 16 and 1 <= p <= 4):
        raise Refused("the secrets file asks for scrypt parameters outside what Tempa accepts")
    return _decode(kdf.get("salt"), "salt"), n, r, p


def open_secrets(document: Mapping[str, Any], tenant_id: str, passphrase: str) -> dict[str, bytes]:
    """The values of a secrets file, by name; Refused when it is no secrets file of `tenant_id`, or the
    passphrase does not open it (or the file was changed: the tag covers all of it)."""
    if document.get("format") != FORMAT or document.get("version") != VERSION:
        raise Refused(f"not a {FORMAT} document of version {VERSION}")
    if document.get("tenant") != tenant_id:
        raise Refused(f"the secrets file is for tenant {document.get('tenant')!r}, not {tenant_id!r}")
    salt, n, r, p = _kdf(document)
    nonce = _decode(document.get("nonce"), "nonce")
    ciphertext = _decode(document.get("ciphertext"), "ciphertext")
    try:
        key = _derive(check_passphrase(passphrase), salt, n, r, p)
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, _aad(tenant_id))
    except (InvalidTag, ValueError):
        raise Refused("the passphrase does not open the secrets file (or the file was changed)") from None
    items = json.loads(plaintext).get("secrets", [])
    return {str(item["name"]): _decode(item["value"], "value") for item in items}
