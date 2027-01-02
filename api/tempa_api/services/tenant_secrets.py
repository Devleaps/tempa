"""A tenant's secrets (TEMPA-053): Git credentials, SSH deploy keys, webhook secrets and MCP credentials.

Values are envelope-encrypted (`tempa_api.secret_store`) and write-only through the API: listing returns
metadata (name, kind, timestamps, and for an SSH key its public key and fingerprint), never a value, and list
queries never select the value columns. Only `reveal` decrypts, for the code that uses a secret (the GitHub
client, the webhook check, the MCP proxy session). Nothing here logs a value or puts one in an exception.

Names: `git_token`, `git_ssh_key` and `webhook_secret`, the first two optionally with a label
(`git_token:overlay`), `mcp_credential:<endpoint>` for an MCP endpoint's upstream headers, and for audit
forwarding (TEMPA-133) `audit_webhook_secret` (the HMAC key) or `audit_otlp_credential` (an OTLP endpoint's
headers). `pull_request_token:<organization>` is what the decision trail check uses on a Git host.

Without a KEK (`TEMPA_SECRETS_KEK`) the store is off: `StoreDisabled` for every write, and `reveal` finds no
secret. Precedence where a secret is used: the tenant's secret, else (home tenant only) the installation's
environment variable, else nothing.
"""

import base64
import hashlib
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from sqlalchemy import Row, select, update
from sqlalchemy.orm import Session, undefer

from tempa_api.db.models import TenantSecret
from tempa_api.secret_store import KekProvider, Sealed, Undecryptable, aad_for, rewrap, seal, unseal

log = logging.getLogger(__name__)

_LABEL = r"[a-z0-9][a-z0-9-]{0,63}"
NAME = re.compile(
    rf"^(?:(?:git_token|git_ssh_key)(?::{_LABEL})?|webhook_secret|(?:mcp_credential|pull_request_token):{_LABEL}"
    r"|audit_webhook_secret|audit_otlp_credential)$"
)
HEADER_KINDS = ("mcp_credential", "audit_otlp_credential")
"""Secrets that are a set of request headers rather than one value."""
_HEADER = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
MAX_VALUE_BYTES = 16 * 1024
MAX_HEADERS = 20
LAST_USED_EVERY = timedelta(minutes=5)
"""`last_used_at` is written at most this often per secret, so a busy secret does not write on every use."""

DISABLED = "the secret store is not configured on this installation (TEMPA_SECRETS_KEK)"


class SecretError(Exception):
    """A refused secret operation; `status` is the HTTP status. The message never contains a value."""

    status = 422


class StoreDisabled(SecretError):
    status = 503


class NotFound(SecretError):
    status = 404


def kind_of(name: str) -> str:
    """The kind a valid name belongs to."""
    return name.split(":", 1)[0]


def check_name(name: str) -> str:
    if not NAME.match(name):
        raise SecretError(
            "a secret name is git_token, git_ssh_key or webhook_secret (the first two optionally with "
            "':<label>'), mcp_credential:<endpoint>, pull_request_token:<organization>, or "
            "audit_webhook_secret or audit_otlp_credential (audit forwarding); labels are "
            "lower-case letters, digits and hyphens"
        )
    return name


@dataclass(frozen=True)
class Prepared:
    """A validated value, ready to seal, with what may be shown about it."""

    value: bytes
    public_key: str | None = None
    fingerprint: str | None = None
    allowed_origin: str | None = None
    """For an `mcp_credential`: the one origin it is handed out for (TEMPA-220)."""


def origin_of(url: str | None) -> str | None:
    """`https://host[:port]` of an https url (lower case, the default port left out); None for anything
    else, so an http, relative or malformed url never matches a credential's origin."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
        return None
    host = parts.hostname.lower()
    host = f"[{host}]" if ":" in host else host
    return f"https://{host}" + (f":{port}" if port not in (None, 443) else "")


def _printable(value: str, what: str) -> str:
    if not value or value != value.strip() or any(c in value for c in "\r\n\t\x00"):
        raise SecretError(f"{what} must be one line without surrounding spaces")
    return value


def prepare(
    name: str, value: str | None, headers: Mapping[str, str] | None, origin: str | None = None
) -> Prepared:
    """Validate a value for the secret `name` (by its kind). Errors say what is wrong, never the value. An
    `mcp_credential` needs `origin`: the https origin (or a url on it) it may be sent to (TEMPA-220)."""
    kind = kind_of(check_name(name))
    if kind != "mcp_credential" and origin is not None:
        raise SecretError("only an mcp_credential takes `origin`")
    if kind in HEADER_KINDS:
        if value is not None or not headers:
            raise SecretError(f"an {kind} secret takes `headers` ({{header name: value}}), not `value`")
        if len(headers) > MAX_HEADERS:
            raise SecretError(f"at most {MAX_HEADERS} headers")
        for header, header_value in headers.items():
            if not _HEADER.match(header):
                raise SecretError("a header name is a token (letters, digits and !#$%&'*+.^_`|~-)")
            _printable(header_value, f"the value of header {header}")
        data = json.dumps(dict(headers), sort_keys=True).encode()
    else:
        if headers is not None or value is None:
            raise SecretError(f"a {kind} secret takes `value`, not `headers`")
        data = value.encode()
    if len(data) > MAX_VALUE_BYTES:
        raise SecretError(f"a secret value is at most {MAX_VALUE_BYTES} bytes")
    if kind == "git_ssh_key":
        return _ssh_private_key(data, name)
    if kind in ("git_token", "webhook_secret", "audit_webhook_secret", "pull_request_token"):
        _printable(value or "", f"a {kind}")
    if kind in ("webhook_secret", "audit_webhook_secret") and len(data) < 16:
        raise SecretError(f"a {kind} is at least 16 characters (openssl rand -base64 32)")
    allowed = origin_of(origin)
    if kind == "mcp_credential" and allowed is None:
        raise SecretError(
            "an mcp_credential needs `origin`, the https address of the MCP server it is for "
            "(https://host[:port]); it is only ever handed out for that address"
        )
    return Prepared(data, allowed_origin=allowed)


def _public(key: Ed25519PrivateKey | RSAPrivateKey, comment: str) -> tuple[str, str]:  # gitleaks:allow
    """The OpenSSH public key line and its `SHA256:` fingerprint (as `ssh-keygen -l` prints it)."""
    public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    blob = base64.b64decode(public.split()[1])
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return f"{public.decode()} {comment}", fingerprint


def _ssh_private_key(data: bytes, name: str) -> Prepared:
    try:
        key = serialization.load_ssh_private_key(data, password=None)
    except (ValueError, TypeError):
        try:
            key = serialization.load_pem_private_key(data, password=None)  # type: ignore[assignment]
        except (ValueError, TypeError):
            raise SecretError(
                "a git_ssh_key is an unencrypted OpenSSH or PEM private key (Ed25519 or RSA); or generate one"
            ) from None
    if not isinstance(key, Ed25519PrivateKey | RSAPrivateKey):  # gitleaks:allow (type names)
        raise SecretError("a git_ssh_key is an Ed25519 or RSA key")
    if isinstance(key, RSAPrivateKey) and key.key_size < 3072:
        raise SecretError("an RSA git_ssh_key has at least 3072 bits; Ed25519 is preferred")
    public_key, fingerprint = _public(key, f"tempa:{name}")
    return Prepared(data, public_key, fingerprint)


def generate_ssh_key(name: str, tenant_id: str) -> Prepared:
    """A new Ed25519 key pair: the private key (OpenSSH format) to seal, the public key to show."""
    if kind_of(check_name(name)) != "git_ssh_key":
        raise SecretError("only a git_ssh_key can be generated")
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    )
    public_key, fingerprint = _public(key, f"tempa:{tenant_id}:{name}")
    return Prepared(private, public_key, fingerprint)


# --- storage -----------------------------------------------------------------------------------------------

METADATA = (
    TenantSecret.name,
    TenantSecret.kind,
    TenantSecret.kek_id,
    TenantSecret.public_key,
    TenantSecret.fingerprint,
    TenantSecret.created_by,
    TenantSecret.created_at,
    TenantSecret.rotated_at,
    TenantSecret.last_used_at,
    TenantSecret.allowed_origin,
)
"""What a list query selects: never `ciphertext` or `wrapped_key`."""


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def metadata_json(row: Row[Any] | TenantSecret, active_kek: str | None) -> dict[str, Any]:
    """A secret as the API shows it: no value, only that it has one."""
    out: dict[str, Any] = {
        "name": row.name,
        "kind": row.kind,
        "has_value": True,
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "rotated_at": _iso(row.rotated_at),
        "last_used_at": _iso(row.last_used_at),
        "kek_id": row.kek_id,
        "needs_rewrap": active_kek is not None and row.kek_id != active_kek,
    }
    if row.kind == "git_ssh_key":
        out["public_key"] = row.public_key
        out["fingerprint"] = row.fingerprint
    if row.kind == "mcp_credential":
        out["allowed_origin"] = row.allowed_origin
    return out


def list_secrets(session: Session, tenant_id: str) -> list[Row[Any]]:
    return list(
        session.execute(
            select(*METADATA).where(TenantSecret.tenant_id == tenant_id).order_by(TenantSecret.name)
        )
    )


def names(session: Session, tenant_id: str) -> set[str]:
    return set(session.scalars(select(TenantSecret.name).where(TenantSecret.tenant_id == tenant_id)))


def _require(kek: KekProvider | None) -> KekProvider:
    if kek is None:
        raise StoreDisabled(DISABLED)
    return kek


def put(
    session: Session, kek: KekProvider | None, tenant_id: str, name: str, prepared: Prepared, actor: str
) -> tuple[TenantSecret, bool]:
    """Store (or replace) the secret `name`. Returns the row and whether it replaced one. Not committed."""
    sealed = seal(_require(kek), prepared.value, aad_for(tenant_id, name))
    row = session.scalar(
        select(TenantSecret).where(TenantSecret.tenant_id == tenant_id, TenantSecret.name == name)
    )
    replaced = row is not None
    if row is None:
        row = TenantSecret(tenant_id=tenant_id, name=name, kind=kind_of(name), created_by=actor)
        session.add(row)
    else:
        row.rotated_at = datetime.now(UTC)
        row.last_used_at = None
    row.ciphertext, row.wrapped_key, row.kek_id = sealed.ciphertext, sealed.wrapped_key, sealed.kek_id
    row.public_key, row.fingerprint = prepared.public_key, prepared.fingerprint
    row.allowed_origin = prepared.allowed_origin
    session.flush()
    session.refresh(row, ["created_at"])
    return row, replaced


def delete(session: Session, kek: KekProvider | None, tenant_id: str, name: str) -> None:
    """Remove the secret `name` (the store must be on, like every write). Not committed."""
    _require(kek)
    row = session.scalar(
        select(TenantSecret).where(TenantSecret.tenant_id == tenant_id, TenantSecret.name == check_name(name))
    )
    if row is None:
        raise NotFound(f"no secret {name!r}")
    session.delete(row)
    session.flush()


def reveal(session: Session, kek: KekProvider | None, tenant_id: str, name: str) -> bytes | None:
    """The value of the tenant's secret `name`, or None: no such secret, the store is off, or it does not
    decrypt (logged as an error, without the value). Records the use (`last_used_at`, at most every few
    minutes); the caller commits."""
    if kek is None:
        return None
    row = session.scalar(
        select(TenantSecret)
        .options(undefer(TenantSecret.ciphertext), undefer(TenantSecret.wrapped_key))
        .where(TenantSecret.tenant_id == tenant_id, TenantSecret.name == name)
    )
    if row is None:
        return None
    try:
        value = unseal(kek, Sealed(row.ciphertext, row.wrapped_key, row.kek_id), aad_for(tenant_id, name))
    except Undecryptable as exc:
        log.error("tenant %s: secret %s does not decrypt (%s, KEK %s)", tenant_id, name, exc, row.kek_id)
        return None
    now = datetime.now(UTC)
    if row.last_used_at is None or now - row.last_used_at >= LAST_USED_EVERY:
        session.execute(update(TenantSecret).where(TenantSecret.id == row.id).values(last_used_at=now))
    return value


def mark_used(session: Session, tenant_id: str, name: str) -> None:
    """Record a use of the secret `name` (`last_used_at`, at most every `LAST_USED_EVERY`) where the use is
    only known after `reveal`, such as a webhook that verified (TEMPA-231). The caller commits."""
    now = datetime.now(UTC)
    session.execute(
        update(TenantSecret)
        .where(
            TenantSecret.tenant_id == tenant_id,
            TenantSecret.name == name,
            (TenantSecret.last_used_at.is_(None)) | (TenantSecret.last_used_at <= now - LAST_USED_EVERY),
        )
        .values(last_used_at=now)
    )


def mcp_headers(value: bytes) -> dict[str, str]:
    data = json.loads(value)
    return {str(k): str(v) for k, v in data.items()}


def allowed_origin(session: Session, tenant_id: str, name: str) -> str | None:
    """The origin a stored `mcp_credential` may be sent to (None: set before TEMPA-220, or no such secret)."""
    return session.scalar(
        select(TenantSecret.allowed_origin).where(
            TenantSecret.tenant_id == tenant_id, TenantSecret.name == name
        )
    )


def rewrap_all(session: Session, kek: KekProvider) -> tuple[int, int]:
    """Re-wrap every visible data key that is not under the active KEK (after a rotation). Returns
    (re-wrapped, failed); a failure (no matching KEK) is logged and left as it is. Not committed."""
    done = failed = 0
    rows = session.scalars(
        select(TenantSecret)
        .options(undefer(TenantSecret.ciphertext), undefer(TenantSecret.wrapped_key))
        .where(TenantSecret.kek_id != kek.active_id)
        .order_by(TenantSecret.tenant_id, TenantSecret.name)
    )
    for row in rows:
        try:
            new = rewrap(
                kek, Sealed(row.ciphertext, row.wrapped_key, row.kek_id), aad_for(row.tenant_id, row.name)
            )
        except Undecryptable as exc:
            log.error("tenant %s: secret %s cannot be re-wrapped (%s)", row.tenant_id, row.name, exc)
            failed += 1
            continue
        row.wrapped_key, row.kek_id = new.wrapped_key, new.kek_id
        done += 1
    session.flush()
    return done, failed
