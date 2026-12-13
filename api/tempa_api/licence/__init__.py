"""The licence file for enterprise modules (TEMPA-323, docs/licence.md).

A licence is a compact JWS signed by Devleaps with Ed25519 (`alg` EdDSA): `header.payload.signature`, each
part base64url without padding, the signature over the ASCII of `header.payload`. The header names the key
(`kid`); the payload says who may run which modules until when:

    {"licence_id": "lic-0001", "customer": "Example BV", "modules": ["evidence"], "developers": 50,
     "not_before": "2027-01-01T00:00:00Z", "expires": "2028-01-01T00:00:00Z", "grace_days": 30}

It is checked offline against the public keys in this image (`PUBLIC_KEYS`, a key id to key map so a key can
rotate): no call home, so an installation without internet works the same. tempa-api reads it from
`TEMPA_LICENCE` (the contents) or `TEMPA_LICENCE_FILE` (a path) at the start and again every day.

Only modules that need a licence (`Module.licence_feature`, or `edition="enterprise"`) look at it; the core,
decide, guardrails, the profile and telemetry never do. A module that needs one is

- `inactive` without a valid licence that lists it (or before `not_before`): it is not loaded;
- `active` until `expires`, then `grace` for `grace_days` (still active, platform owners are told);
- `read_only` after that: its routes answer reads, and 403 to every change.

This module is pure: parsing, verifying and the states take the time and the keys as arguments.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from tempa_api.profile.signing import b64url, unb64url

ALG = "EdDSA"
TYP = "tempa-licence+jws"

PUBLIC_KEYS: Mapping[str, str] = {
    "devleaps-2027": "EkXnFDsMagzn6H7lknK96pZAYhQFjxJIPkzdECrpsNw",
}
"""Devleaps' licence keys: key id to the raw 32-byte Ed25519 public key, base64url without padding. The
private halves are generated and kept offline by Devleaps (`python -m tempa_api.licence public-key --key
<file>` prints a public half): without a key here, no licence is valid. Keep the previous key while licences
signed with it are still out."""

NOTICE_DAYS = 30
"""Platform owners see a notice this many days before a licence expires."""

ModuleState = Literal["active", "grace", "read_only", "inactive"]
LicenceState = Literal["none", "invalid", "not_yet_valid", "valid", "grace", "expired"]


class LicenceError(ValueError):
    """A licence that cannot be read or does not verify; the message never holds the licence itself."""


class LicencePayload(BaseModel):
    """What a licence grants. Unknown fields are kept for newer issuers and ignored here."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    licence_id: str = Field(min_length=1, max_length=100)
    customer: str = Field(min_length=1, max_length=200)
    modules: tuple[str, ...]
    developers: int | None = Field(None, ge=0)
    not_before: datetime
    expires: datetime
    grace_days: int = Field(0, ge=0, le=365)

    @field_validator("not_before", "expires")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("needs a time zone, such as 2027-01-01T00:00:00Z")
        return value.astimezone(UTC)

    @property
    def grace_ends(self) -> datetime:
        return self.expires + timedelta(days=self.grace_days)

    def json_body(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


@dataclass(frozen=True)
class Licence:
    key_id: str
    payload: LicencePayload


def _segment(value: str, name: str) -> bytes:
    try:
        return unb64url(value)
    except ValueError:
        raise LicenceError(f"the licence's {name} is not base64url") from None


def verify(token: str, keys: Mapping[str, str]) -> Licence:
    """The licence in `token` when its signature verifies with the key its header names; LicenceError
    otherwise (malformed, an unknown key id, a wrong signature, a payload that is not a licence)."""
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise LicenceError("a licence has three parts separated by dots")
    try:
        header = json.loads(_segment(parts[0], "header"))
    except ValueError:
        raise LicenceError("the licence's header is not JSON") from None
    if not isinstance(header, dict) or header.get("alg") != ALG or header.get("typ") != TYP:
        raise LicenceError(f"the licence's header must have alg {ALG} and typ {TYP}")
    key_id = header.get("kid")
    if not isinstance(key_id, str) or key_id not in keys:
        raise LicenceError(f"the licence is signed with key {key_id!r}, which this tempa-api does not know")
    try:
        public = Ed25519PublicKey.from_public_bytes(unb64url(keys[key_id]))
        public.verify(_segment(parts[2], "signature"), f"{parts[0]}.{parts[1]}".encode("ascii"))
    except (InvalidSignature, ValueError):
        raise LicenceError("the licence's signature does not verify: it was changed or not issued") from None
    try:
        payload = LicencePayload.model_validate_json(_segment(parts[1], "payload"))
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False)
        )
        raise LicenceError(f"the licence's payload is not valid: {problems}") from None
    return Licence(key_id=key_id, payload=payload)


def issue(private_key: Ed25519PrivateKey, key_id: str, payload: LicencePayload) -> str:
    """A signed licence (Devleaps' side; `python -m tempa_api.licence issue`)."""
    header = b64url(json.dumps({"alg": ALG, "typ": TYP, "kid": key_id}, separators=(",", ":")).encode())
    body = b64url(json.dumps(payload.json_body(), separators=(",", ":"), sort_keys=True).encode())
    signature = b64url(private_key.sign(f"{header}.{body}".encode("ascii")))
    return f"{header}.{body}.{signature}"


@dataclass(frozen=True)
class Check:
    """The installation's licence as read at one moment: the licence when it verified, else why not."""

    licence: Licence | None = None
    problem: str | None = None
    """Why there is no valid licence although one was given (invalid); None with no licence: none given."""
    checked_at: datetime | None = None

    def state(self, now: datetime) -> LicenceState:
        if self.licence is None:
            return "invalid" if self.problem else "none"
        payload = self.licence.payload
        if now < payload.not_before:
            return "not_yet_valid"
        if now <= payload.expires:
            return "valid"
        return "grace" if now <= payload.grace_ends else "expired"

    def module_state(self, name: str | None, now: datetime) -> ModuleState:
        """A module's state under this licence; `name` is what the licence must list (None: no licence
        needed, always active)."""
        if name is None:
            return "active"
        if self.licence is None or name not in self.licence.payload.modules:
            return "inactive"
        state = self.state(now)
        if state == "valid":
            return "active"
        if state == "grace":
            return "grace"
        return "read_only" if state == "expired" else "inactive"

    def reason(self, name: str, now: datetime) -> str:
        """Why a module that needs the licence is not fully active, for a log line or a refusal."""
        state = self.module_state(name, now)
        if self.licence is None:
            return self.problem or "no licence is installed (TEMPA_LICENCE_FILE or TEMPA_LICENCE)"
        payload = self.licence.payload
        if name not in payload.modules:
            return f"licence {payload.licence_id} does not include the module {name}"
        if state == "inactive":
            return f"licence {payload.licence_id} is valid from {payload.not_before.date().isoformat()}"
        if state == "read_only":
            return (
                f"licence {payload.licence_id} expired on {payload.expires.date().isoformat()} and its grace "
                f"period ended on {payload.grace_ends.date().isoformat()}"
            )
        return f"licence {payload.licence_id} expires on {payload.expires.date().isoformat()}"

    def notice(self, now: datetime) -> str | None:
        """The line platform owners see from 30 days before the licence expires (None: nothing to say)."""
        if self.licence is None:
            return None if self.problem is None else f"The Tempa licence is not valid: {self.problem}."
        payload = self.licence.payload
        state = self.state(now)
        expires = payload.expires.date().isoformat()
        grace_ends = payload.grace_ends.date().isoformat()
        if state == "expired":
            return (
                f"The Tempa licence expired on {expires}: its modules are read-only until a new licence is "
                "installed."
            )
        if state == "grace":
            return (
                f"The Tempa licence expired on {expires}: its modules turn read-only on {grace_ends} unless "
                "a new licence is installed."
            )
        if state == "valid" and payload.expires - now <= timedelta(days=NOTICE_DAYS):
            return f"The Tempa licence expires on {expires}: ask Devleaps for a new one."
        return None

    def public_json(self, now: datetime) -> dict[str, Any]:
        """What discovery and `GET /v1/me` report: the state and the dates, never the licence itself, its id
        or the customer."""
        payload = self.licence.payload if self.licence else None
        return {
            "state": self.state(now),
            "expires": payload.expires.isoformat() if payload else None,
            "grace_ends": payload.grace_ends.isoformat() if payload else None,
        }


def check(token: str | None, keys: Mapping[str, str], now: datetime) -> Check:
    """Read a licence's text (None: none installed)."""
    if token is None or not token.strip():
        return Check(checked_at=now)
    try:
        return Check(licence=verify(token, keys), checked_at=now)
    except LicenceError as exc:
        return Check(problem=str(exc), checked_at=now)


def private_key_from_pem(data: bytes) -> Ed25519PrivateKey:
    """An Ed25519 private key in PEM (`openssl genpkey -algorithm ed25519`)."""
    key = load_pem_private_key(data, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise LicenceError("the key is not an Ed25519 private key")
    return key
