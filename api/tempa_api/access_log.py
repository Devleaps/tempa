"""Secrets and e-mail addresses out of uvicorn's access log (docs/operations.md "Logging").

uvicorn logs every request line, query string included, on the `uvicorn.access` logger. Several sign-in steps
carry a secret in the query: the invite token (`invite`), the e-mail link (`token`), the OAuth `code` and
`state`, the device code (`user_code`, `device`), the signed MCP request (`mcp`), and the CLI sends its raw
git remote (`repo`, `remote`), which may hold a token. Other keys hold an e-mail address (`user`, the audit
log's `actor` and `target`). A filter on that logger replaces the values of those keys with `[redacted]`
before any handler formats the line; the path and the other keys stay, for debugging.

A key is sensitive when its name is in `SENSITIVE_KEYS` or contains a word of `SENSITIVE_PARTS`; a value
with an `@` in it (an e-mail address, a URL with credentials) is redacted under any key.
"""

import logging
from urllib.parse import unquote_plus

REDACTED = "[redacted]"

SENSITIVE_KEYS = frozenset(
    {
        "device",
        "mcp",
        "user",
        "actor",
        "target",
        "repo",
        "remote",
        "work_item",
        "sig",
        "jwt",
        "otp",
        "pin",
        "q",
    }
)
"""Whole key names: `device` is a device code, `mcp` a signed MCP authorization request, `user`, `actor` and
`target` an e-mail address, `repo` and `remote` a raw git remote, `q` an operator's search (part of an
address or a name, TEMPA-282), `work_item` a work item key that names its repo (#678)."""

SENSITIVE_PARTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "code",
    "state",
    "verifier",
    "nonce",
    "invite",
    "link",  # the signed request of Add a login (TEMPA-212)
    "ticket",
    "signature",
    "credential",
    "session",
    "assertion",
    "auth",
    "key",
    "email",
)
"""Words that make a key sensitive wherever they appear: `code` covers `user_code`, `device_code` and
`code_challenge`, `state` covers `session_state`, `token` covers `access_token` and `refresh_token`."""


def sensitive(key: str) -> bool:
    name = unquote_plus(key).strip().lower()
    return name in SENSITIVE_KEYS or any(part in name for part in SENSITIVE_PARTS)


def _redact_pair(pair: str) -> str:
    key, sep, value = pair.partition("=")
    if not sep or not value:
        return pair
    if sensitive(key) or "@" in unquote_plus(value):
        return f"{key}={REDACTED}"
    return pair


def redact(target: str) -> str:
    """A request target (path and query) with the values of sensitive query keys replaced."""
    path, sep, query = target.partition("?")
    if not sep:
        return target
    return f"{path}?{'&'.join(_redact_pair(pair) for pair in query.split('&'))}"


class RedactQuery(logging.Filter):
    """Rewrites the request target in uvicorn's access record (`client, method, target, version, status`):
    every string argument with a query string, so a change in uvicorn's argument order lets none through."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact(arg) if isinstance(arg, str) and "?" in arg else arg for arg in record.args
            )
        return True


def install() -> None:
    """Once per process. uvicorn configures its loggers before it loads the app and leaves a logger's filters
    alone when it does, so the filter applies in the container as in the tests."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactQuery) for f in access.filters):
        access.addFilter(RedactQuery())
