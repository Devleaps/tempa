"""Secrets in a query string stay out of uvicorn's access log.

Seen on dev: `"POST /v1/auth/email/start?state=…&code_challenge=…&invite=tinv_<token> HTTP/1.1" 200` in the
API log, where docs/auth.md promises the invite token is never held anywhere. The request line goes through
the `uvicorn.access` logger; tempa-api installs a filter on it that redacts the values of sensitive keys
(tempa_api/access_log.py).

Every token below is fictional.
"""

import io
import logging
import logging.config
import socket
import threading
import time
from collections.abc import Iterator, Sequence

import httpx
import pytest
import uvicorn
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute
from uvicorn.config import LOGGING_CONFIG
from uvicorn.logging import AccessFormatter

from tempa_api import access_log
from tempa_api.main import create_app

INVITE = "tinv_zzTestInviteTokenNotReal0123456789abcdef"
LINK = "zzTestMagicLinkTokenNotReal0123456789"


@pytest.fixture
def served() -> Iterator[tuple[str, io.StringIO]]:
    """tempa-api under uvicorn as the Dockerfile starts it (uvicorn's logging config, then the app), with
    the access log captured in uvicorn's own format."""
    config = uvicorn.Config(
        "tempa_api.main:create_app", factory=True, lifespan="off", log_config=LOGGING_CONFIG, access_log=True
    )
    captured = io.StringIO()
    handler = logging.StreamHandler(captured)
    handler.setFormatter(AccessFormatter(LOGGING_CONFIG["formatters"]["access"]["fmt"], use_colors=False))
    access = logging.getLogger("uvicorn.access")
    access.addHandler(handler)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        host, port = sock.getsockname()
        yield f"http://{host}:{port}", captured
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        access.removeHandler(handler)
        sock.close()


def test_the_invite_token_is_not_in_the_access_log(served: tuple[str, io.StringIO]) -> None:
    base, log = served
    httpx.post(
        f"{base}/v1/auth/email/start?state=zz-test-state&code_challenge=zz-test-challenge&invite={INVITE}"
    )
    httpx.get(f"{base}/v1/auth/email/callback?token={LINK}")
    lines = log.getvalue()
    assert "/v1/auth/email/start?" in lines
    assert "/v1/auth/email/callback?" in lines
    assert INVITE not in lines
    assert LINK not in lines
    assert "zz-test-state" not in lines
    assert "invite=[redacted]" in lines
    assert "token=[redacted]" in lines


def test_an_ordinary_request_line_stays_readable(served: tuple[str, io.StringIO]) -> None:
    base, log = served
    httpx.get(f"{base}/healthz?limit=5&harness=claude-code")
    assert '"GET /healthz?limit=5&harness=claude-code HTTP/1.1" 200' in log.getvalue()


# --- what is redacted ---------------------------------------------------------------------------------------

SECRET_KEYS = [
    "token",
    "invite",
    "code",
    "state",
    "session_state",
    "user_code",
    "device_code",
    "device",
    "code_challenge",
    "code_verifier",
    "client_secret",
    "access_token",
    "refresh_token",
    "id_token",
    "key",
    "api_key",
    "signature",
    "sig",
    "ticket",
    "nonce",
    "password",
    "mcp",
    "user",
    "actor",
    "target",
    "email",
    "session_id",
    "repo",
    "remote",
    "work_item",
]


@pytest.mark.parametrize("key", SECRET_KEYS)
def test_a_sensitive_value_is_redacted(key: str) -> None:
    assert access_log.redact(f"/v1/x?{key}=zz-test-secret") == f"/v1/x?{key}={access_log.REDACTED}"


@pytest.mark.parametrize("key", ["Invite", "TOKEN", "%69nvite", "User_Code"])
def test_the_key_is_matched_however_it_is_written(key: str) -> None:
    assert "zz-test-secret" not in access_log.redact(f"/v1/x?{key}=zz-test-secret")


def test_ordinary_keys_and_the_path_stay_readable() -> None:
    target = "/v1/audit?limit=100&before=42&from=2026-11-01T00%3A00%3A00Z&harness=claude-code&status=open"
    assert access_log.redact(target) == target


def test_only_the_sensitive_values_go() -> None:
    target = "/v1/auth/email/start?state=zz-a&tenant=zz-test-tenant&invite=tinv_zz&signup=1"
    assert access_log.redact(target) == (
        "/v1/auth/email/start?state=[redacted]&tenant=zz-test-tenant&invite=[redacted]&signup=1"
    )


def test_a_url_with_credentials_is_redacted_under_any_key() -> None:
    target = "/v1/x?origin=https%3A%2F%2Fx-access-token%3Azz-test-ghs%40example.com%2Forg%2Frepo&n=1"
    assert access_log.redact(target) == "/v1/x?origin=[redacted]&n=1"


@pytest.mark.parametrize("value", ["zz-test%40example.com", "zz-test@example.com", "zz+test%40example.com"])
def test_an_email_address_is_redacted_under_any_key(value: str) -> None:
    assert access_log.redact(f"/v1/x?who={value}&n=1") == "/v1/x?who=[redacted]&n=1"


def test_a_url_without_credentials_stays() -> None:
    target = "/v1/oauth/authorize?redirect_uri=http%3A%2F%2F127.0.0.1%3A33418%2Fcallback&response_type=code"
    assert access_log.redact(target) == target


@pytest.mark.parametrize(
    "target", ["/healthz", "/v1/x?", "/v1/x?invite", "/v1/x?invite=", "/v1/x?a=1&&b=2", "/v1/x?token=a=b"]
)
def test_odd_targets_keep_their_path_and_lose_no_secret(target: str) -> None:
    redacted = access_log.redact(target)
    assert redacted.split("?")[0] == target.split("?")[0]
    assert "a=b" not in redacted


def test_the_filter_rewrites_uvicorns_record_and_keeps_its_shape() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", f"/v1/x?invite={INVITE}&n=1", "1.1", 200),
        None,
    )
    assert access_log.RedactQuery().filter(record)
    assert record.getMessage() == '127.0.0.1:5000 - "GET /v1/x?invite=[redacted]&n=1 HTTP/1.1" 200'


def test_installed_once_and_kept_when_uvicorn_configures_logging_again() -> None:
    access_log.install()
    access_log.install()
    logging.config.dictConfig(LOGGING_CONFIG)
    filters = logging.getLogger("uvicorn.access").filters
    assert len([f for f in filters if isinstance(f, access_log.RedactQuery)]) == 1


# --- every query parameter of tempa-api is judged -----------------------------------------------------------

READABLE = {
    "action",
    "after",
    "against",
    "billed_to",  # who pays for a partner's client: client or partner (TEMPA-253)
    "before",
    "client",
    "client_id",
    "cli_version",
    "commit",  # a commit's id, to narrow a timeline to
    "column_limit",  # work board paging: step:count (#675)
    "confirm",
    "counts",
    "days",
    "error",
    "error_description",
    "filename",
    "filter",  # Fleet: stale or behind (TEMPA-276)
    "first",
    "forbid",
    "format",
    "from",
    "grace_hours",
    "group",  # work board paging: column or all (#675)
    "harness",
    "include_revoked",
    "kind",
    "last",
    "limit",
    "month",
    "needs_attention",
    "node",
    "offset",
    "order",
    "partner",  # a partner tenant's id: the operator's list of its clients (TEMPA-253)
    "path",
    "pending",
    "policy",
    "pr_number",  # a decision trail's pull request number (#678)
    "redirect_uri",
    "resource",
    "response_type",
    "revision",
    "scope",
    "signup",
    "sort",
    "source",
    "status",
    "tenant",
    "title",
    "to",
    "version",
    "visibility",
}
"""Query parameters that carry no secret and no personal data, so they stay readable in the access log."""


def _api_routes(routes: Sequence[BaseRoute]) -> Iterator[APIRoute]:
    """FastAPI keeps an included router as one entry that points at the original (its `original_router`)."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from _api_routes(included.routes)


def _query_params(dependant: Dependant) -> Iterator[str]:
    for param in dependant.query_params:
        yield param.alias
    for sub in dependant.dependencies:
        yield from _query_params(sub)


def test_every_query_parameter_is_either_redacted_or_known_to_be_harmless() -> None:
    """A new query parameter must be judged: add it to READABLE, or make sure `sensitive` catches it."""
    names = {name for route in _api_routes(create_app().routes) for name in _query_params(route.dependant)}
    unjudged = {name for name in names if not access_log.sensitive(name) and name not in READABLE}
    assert unjudged == set()
    assert {
        "invite",
        "token",
        "state",
        "code",
        "user_code",
        "mcp",
        "device",
        "user",
        "repo",
        "remote",
        "q",
    } <= names
