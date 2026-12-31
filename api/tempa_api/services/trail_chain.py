"""What the decision trails share (docs/telemetry.md "Decision trail"): the error they answer with, how
content is hashed and stored, and the check of a hash chain. The pull request trails
(`services.decision_trail`) and the session trails (`services.session_trail`) each chain their own fields."""

import gzip
import hashlib
import json
from dataclasses import dataclass
from typing import Any

from tempa_api.profile import normalize_remote

GENESIS = "0" * 64
"""The `prev_hash` of a chain's first link."""


class TrailError(Exception):
    def __init__(self, status: int, message: str, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra or {}
        """More keys for the answer's body, for the CLI to act on (`code`, `last_seq`)."""


@dataclass(frozen=True)
class Verification:
    ok: bool
    checked: int
    broken_at: int | None = None
    """The first link (its `seq`) that does not continue the chain."""
    reason: str | None = None

    def json(self) -> dict[str, Any]:
        return {"ok": self.ok, "checked": self.checked, "broken_at": self.broken_at, "reason": self.reason}


def digest(prev_hash: str, fields: dict[str, Any]) -> str:
    """sha256 of the previous hash and the canonical JSON of the chained fields. Pure."""
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((prev_hash + canonical).encode()).hexdigest()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compress(text_: str) -> bytes:
    """gzip, without a timestamp, so the same transcript compresses to the same bytes."""
    return gzip.compress(text_.encode(), mtime=0)


def decompress(data: bytes) -> str:
    return gzip.decompress(data).decode()


def records(text_: str) -> list[Any]:
    """Redacted JSONL as parsed records (a line that is not JSON as `{"text": line}`)."""
    out: list[Any] = []
    for line in text_.split("\n"):
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"text": line})
    return out


def repo_key(repo: str) -> str:
    """The repo as the profile and the work board name it (`github.com/org/repo`)."""
    return normalize_remote(repo) or repo.strip().lower()
