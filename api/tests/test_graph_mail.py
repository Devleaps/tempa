"""The Microsoft Graph mail transport (TEMPA-196).

Nothing here reaches Microsoft: `FakeGraph` plays Entra's token endpoint and Graph's `sendMail` behind an
`httpx.MockTransport`, and the clock is the test's. The settings tests need no database; the sign-in and
invite tests at the end run the real routes with the fake Graph as the mail transport.
"""

import json
import logging
import threading
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy.engine import Engine

from tempa_api.config import Settings, graph_mailbox
from tempa_api.mail import (
    TOKEN_MARGIN_SECONDS,
    GraphTransport,
    MailError,
    OutgoingMail,
    get_mail_transport,
    transport_for,
)
from tests import test_email_login, test_memberships
from tests.test_email_login import ANN, Recorder, ask, email, mailed
from tests.test_google_github_login import SECRET, WEB, member
from tests.test_memberships import OWNER, invite

acme = test_email_login.acme
https = test_email_login.https
people = test_memberships.people
"""Fixtures of tests/test_email_login.py and tests/test_memberships.py."""

TENANT = "00000000-0000-4000-8000-0000000000aa"
CLIENT = "00000000-0000-4000-8000-0000000000bb"
CLIENT_SECRET = "zz-test-graph-client-secret-value"
SENDER = "tempa@example.com"
MAIL = OutgoingMail(
    to="ann@example.com", subject="Your Tempa sign-in link", body="Sign in: https://t.test/x\n"
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeGraph:
    """Entra's token endpoint and Graph's sendMail, as far as tempa-api uses them. Records every request."""

    def __init__(self, expires_in: Any = 3599) -> None:
        self.expires_in = expires_in
        self.issued: list[str] = []
        self.token_requests: list[dict[str, list[str]]] = []
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        """(path, Authorization header, JSON body) per sendMail."""
        self.token_answer: Callable[[], httpx.Response] | None = None
        self.send_answer: Callable[[], httpx.Response] | None = None
        self.lock = threading.Lock()

    def transport(self, clock: Callable[[], float] | None = None) -> GraphTransport:
        return GraphTransport(
            TENANT,
            CLIENT,
            CLIENT_SECRET,
            timeout=5,
            transport=httpx.MockTransport(self.handle),
            clock=clock or Clock(),
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            assert request.url.path == f"/{TENANT}/oauth2/v2.0/token"
            with self.lock:
                self.token_requests.append(parse_qs(request.content.decode()))
                if self.token_answer is not None:
                    return self.token_answer()
                token = f"zz-test-access-token-{len(self.issued) + 1}"
                self.issued.append(token)
            return httpx.Response(
                200, json={"token_type": "Bearer", "expires_in": self.expires_in, "access_token": token}
            )
        assert request.url.host == "graph.microsoft.com"
        self.sent.append((request.url.path, request.headers["authorization"], json.loads(request.content)))
        if self.send_answer is not None:
            return self.send_answer()
        return httpx.Response(202)


@pytest.fixture
def graph() -> FakeGraph:
    return FakeGraph()


# --- sending -----------------------------------------------------------------------------------------------


def test_a_mail_goes_out_as_the_mailbox_with_a_client_credentials_token(graph: FakeGraph) -> None:
    graph.transport().send(MAIL, f"Tempa <{SENDER}>")
    [form] = graph.token_requests
    assert form == {
        "grant_type": ["client_credentials"],
        "client_id": [CLIENT],
        "client_secret": [CLIENT_SECRET],
        "scope": ["https://graph.microsoft.com/.default"],
    }
    [(path, authorization, body)] = graph.sent
    assert path == f"/v1.0/users/{SENDER}/sendMail"
    assert authorization == "Bearer zz-test-access-token-1"
    assert body == {
        "message": {
            "subject": "Your Tempa sign-in link",
            "body": {"contentType": "Text", "content": "Sign in: https://t.test/x\n"},
            "toRecipients": [{"emailAddress": {"address": "ann@example.com"}}],
            "internetMessageHeaders": [{"name": "X-Auto-Response-Suppress", "value": "All"}],
        },
        "saveToSentItems": False,
    }


def test_the_token_is_reused_until_shortly_before_it_expires(graph: FakeGraph) -> None:
    clock = Clock()
    transport = graph.transport(clock)
    transport.send(MAIL, SENDER)
    clock.now += 3599 - TOKEN_MARGIN_SECONDS - 1
    transport.send(MAIL, SENDER)
    assert len(graph.token_requests) == 1
    clock.now += 1
    transport.send(MAIL, SENDER)
    assert len(graph.token_requests) == 2
    assert [a for _, a, _ in graph.sent] == [
        "Bearer zz-test-access-token-1",
        "Bearer zz-test-access-token-1",
        "Bearer zz-test-access-token-2",
    ]


@pytest.mark.parametrize("expires_in", [60, "60", 0])
def test_a_short_lived_token_is_not_kept(expires_in: Any) -> None:
    graph = FakeGraph(expires_in=expires_in)
    transport = graph.transport()
    transport.send(MAIL, SENDER)
    transport.send(MAIL, SENDER)
    assert len(graph.token_requests) == 2


def test_concurrent_mails_share_one_token_request(graph: FakeGraph) -> None:
    transport = graph.transport()
    start = threading.Barrier(8)

    def send() -> None:
        start.wait()
        transport.send(MAIL, SENDER)

    threads = [threading.Thread(target=send) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(graph.token_requests) == 1 and len(graph.sent) == 8


# --- failures ----------------------------------------------------------------------------------------------


def graph_error(status: int, code: str, message: str) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(status, json={"error": {"code": code, "message": message}})


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "InvalidAuthenticationToken"),
        (403, "ErrorAccessDenied"),
        (404, "ErrorInvalidUser"),
        (429, "ApplicationThrottled"),
        (500, "generalException"),
        (503, "ServiceNotAvailable"),
    ],
)
def test_a_refused_mail_names_the_status_and_graphs_code_only(
    graph: FakeGraph, status: int, code: str
) -> None:
    graph.send_answer = graph_error(status, code, f"echo of {MAIL.body} for {MAIL.to}")
    with pytest.raises(MailError) as failed:
        graph.transport().send(MAIL, SENDER)
    assert str(failed.value) == f"Graph sendMail refused ({status} {code})"
    assert failed.value.__cause__ is None


def test_a_401_drops_the_cached_token(graph: FakeGraph) -> None:
    transport = graph.transport()
    graph.send_answer = graph_error(401, "InvalidAuthenticationToken", "expired")
    with pytest.raises(MailError):
        transport.send(MAIL, SENDER)
    graph.send_answer = None
    transport.send(MAIL, SENDER)
    assert len(graph.token_requests) == 2
    assert graph.sent[-1][1] == "Bearer zz-test-access-token-2"


def test_other_refusals_keep_the_token(graph: FakeGraph) -> None:
    transport = graph.transport()
    graph.send_answer = graph_error(
        403, "ErrorAccessDenied", "Blocked by tenant configured AppOnly AccessPolicy"
    )
    with pytest.raises(MailError, match="403 ErrorAccessDenied"):
        transport.send(MAIL, SENDER)
    graph.send_answer = None
    transport.send(MAIL, SENDER)
    assert len(graph.token_requests) == 1


def test_a_refused_token_names_entras_error_and_number_only(graph: FakeGraph) -> None:
    graph.token_answer = lambda: httpx.Response(
        401,
        json={
            "error": "invalid_client",
            "error_description": f"AADSTS7000215: Invalid client secret provided: {CLIENT_SECRET}",
            "error_codes": [7000215],
        },
    )
    with pytest.raises(MailError) as failed:
        graph.transport().send(MAIL, SENDER)
    assert str(failed.value) == "Graph token refused (401 invalid_client AADSTS7000215)"
    assert graph.sent == []


@pytest.mark.parametrize(
    "answer",
    [
        lambda: httpx.Response(500, text="<html>oops</html>"),
        lambda: httpx.Response(500, json=["not", "an", "object"]),
        lambda: httpx.Response(500, json={"error": {"code": "<script>alert(1)</script>"}}),
        lambda: httpx.Response(500, json={"error": {"code": "x" * 200}}),
        lambda: httpx.Response(500, json={"error": {"code": 42}, "error_codes": ["7000215"]}),
    ],
)
def test_graphs_answer_is_untrusted(graph: FakeGraph, answer: Callable[[], httpx.Response]) -> None:
    graph.send_answer = answer
    with pytest.raises(MailError) as failed:
        graph.transport().send(MAIL, SENDER)
    assert str(failed.value) == "Graph sendMail refused (500 -)"


@pytest.mark.parametrize(
    "body",
    [
        {"expires_in": 3599},
        {"access_token": "", "expires_in": 3599},
        {"access_token": "t"},
        {"access_token": "t", "expires_in": "²"},
        {"access_token": "t", "expires_in": 1.5},
        ["t"],
    ],
)
def test_a_token_answer_without_a_token_is_a_mail_error(graph: FakeGraph, body: Any) -> None:
    graph.token_answer = lambda: httpx.Response(200, json=body)
    with pytest.raises(MailError, match=r"Graph token answer without a token \(200\)"):
        graph.transport().send(MAIL, SENDER)
    assert graph.sent == []


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
def test_no_answer_is_a_mail_error(error: type[httpx.TransportError]) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise error("no route", request=request)

    transport = GraphTransport(TENANT, CLIENT, CLIENT_SECRET, transport=httpx.MockTransport(unreachable))
    with pytest.raises(MailError) as failed:
        transport.send(MAIL, SENDER)
    assert str(failed.value) == f"Graph token failed ({error.__name__})"
    assert failed.value.__cause__ is None and failed.value.__suppress_context__


def test_a_sender_that_is_not_a_mailbox_is_refused_before_any_request(graph: FakeGraph) -> None:
    with pytest.raises(MailError, match="not a mailbox address"):
        graph.transport().send(MAIL, "someone/../../me@example.com")
    assert graph.token_requests == [] and graph.sent == []


def test_no_secret_token_or_content_reaches_the_log(
    graph: FakeGraph, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    transport = graph.transport()
    transport.send(MAIL, SENDER)
    graph.send_answer = graph_error(403, "ErrorAccessDenied", f"echo {MAIL.body}")
    with pytest.raises(MailError) as failed:
        transport.send(MAIL, SENDER)
    logging.getLogger("tempa.mail").warning("mail failed: %s", failed.value)
    logged = "\n".join(r.getMessage() for r in caplog.records) + repr(transport) + str(failed.value)
    for secret in (CLIENT_SECRET, "zz-test-access-token", "Sign in: https://t.test/x", MAIL.to):
        assert secret not in logged, secret


# --- settings: refuse to start with half a configuration ----------------------------------------------------

GRAPH: dict[str, Any] = {
    "mail_transport": "graph",
    "graph_tenant_id": TENANT,
    "graph_client_id": CLIENT,
    "graph_client_secret": SecretStr(CLIENT_SECRET),
    "mail_from": SENDER,
    "token_secret": SECRET,
}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"graph_tenant_id": None}, "TEMPA_MAIL_TRANSPORT=graph needs TEMPA_GRAPH_TENANT_ID"),
        ({"graph_client_id": ""}, "TEMPA_MAIL_TRANSPORT=graph needs TEMPA_GRAPH_CLIENT_ID"),
        ({"graph_client_secret": None}, "TEMPA_MAIL_TRANSPORT=graph needs TEMPA_GRAPH_CLIENT_SECRET"),
        ({"graph_client_secret": SecretStr("")}, "needs TEMPA_GRAPH_CLIENT_SECRET"),
        ({"mail_from": None}, "TEMPA_MAIL_TRANSPORT=graph needs TEMPA_MAIL_FROM"),
        (
            {"graph_tenant_id": "devleaps.onmicrosoft.com"},
            "TEMPA_GRAPH_TENANT_ID must be the Entra directory",
        ),
        ({"graph_tenant_id": f"{TENANT}/../x"}, "TEMPA_GRAPH_TENANT_ID must be"),
        ({"graph_client_id": "tempa-mail"}, "TEMPA_GRAPH_CLIENT_ID must be the mail app registration's"),
        ({"mail_from": "tempa"}, "TEMPA_MAIL_FROM must be the sender mailbox's address"),
        ({"mail_from": "tempa@localhost"}, "TEMPA_MAIL_FROM must be"),
        ({"mail_from": "a/b@example.com"}, "TEMPA_MAIL_FROM must be"),
        ({"token_secret": None}, "e-mail sign-in needs TEMPA_TOKEN_SECRET"),
    ],
)
def test_half_a_graph_configuration_refuses_to_start(change: dict[str, Any], message: str) -> None:
    values = {k: v for k, v in (GRAPH | change).items() if v is not None}
    with pytest.raises(ValidationError, match=message):
        Settings(**values)


def test_the_default_sender_is_not_enough_for_graph() -> None:
    values = {k: v for k, v in GRAPH.items() if k != "mail_from"}
    with pytest.raises(ValidationError, match="needs TEMPA_MAIL_FROM"):
        Settings(**values)


def test_the_graph_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "TEMPA_MAIL_TRANSPORT": "graph",
        "TEMPA_GRAPH_TENANT_ID": TENANT,
        "TEMPA_GRAPH_CLIENT_ID": CLIENT,
        "TEMPA_GRAPH_CLIENT_SECRET": CLIENT_SECRET,
        "TEMPA_TOKEN_SECRET": SECRET,
    }.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError, match="needs TEMPA_MAIL_FROM"):
        Settings()
    monkeypatch.setenv("TEMPA_MAIL_FROM", f"Tempa <{SENDER}>")
    settings = Settings()
    assert settings.email_login_on() and CLIENT_SECRET not in repr(settings)


def test_graph_without_a_token_secret_still_mails_invites() -> None:
    values = {k: v for k, v in GRAPH.items() if k != "token_secret"}
    assert not Settings(**values, email_login=False).email_login_on()


@pytest.mark.parametrize(
    ("sender", "mailbox"),
    [
        ("tempa@example.com", "tempa@example.com"),
        ("Tempa <tempa-dev@example.com>", "tempa-dev@example.com"),
        ('"Tempa, dev" <tempa.dev+x@mail.example.com>', "tempa.dev+x@mail.example.com"),
        ("Tempa", None),
        ("<>", None),
        ("tempa?x=1@example.com", None),
    ],
)
def test_the_mailbox_is_the_address_in_the_sender(sender: str, mailbox: str | None) -> None:
    assert graph_mailbox(sender) == mailbox


def test_the_graph_settings_make_one_graph_transport_per_configuration() -> None:
    settings = Settings(**GRAPH, graph_timeout_seconds=7)
    transport = transport_for(settings)
    assert isinstance(transport, GraphTransport)
    assert (transport.tenant_id, transport.client_id) == (TENANT, CLIENT)
    assert transport.timeout == 7
    assert transport_for(Settings(**GRAPH, graph_timeout_seconds=7)) is transport  # the token is kept
    other = Settings(**(GRAPH | {"graph_client_secret": SecretStr("zz-test-rotated-secret")}))
    assert transport_for(other) is not transport
    assert CLIENT_SECRET not in repr(transport)


# --- the e-mail sign-in and invites with Graph -------------------------------------------------------------


@pytest.fixture
def graph_mail(app: FastAPI, settings: Settings, graph: FakeGraph) -> FakeGraph:
    """tempa-api configured for Graph; its mail goes to the fake Graph."""
    settings.token_secret = SECRET
    settings.web_url = WEB
    settings.mail_transport = "graph"
    settings.mail_from = f"Tempa <{SENDER}>"
    transport = graph.transport()
    app.dependency_overrides[get_mail_transport] = lambda: transport
    return graph


def test_the_email_sign_in_is_offered_with_graph(https: TestClient, graph_mail: FakeGraph) -> None:
    assert https.get("/v1/auth/providers").json() == {"providers": [{"id": "email", "name": "E-mail"}]}


def test_a_sign_in_mail_goes_out_through_graph(
    https: TestClient, graph_mail: FakeGraph, acme: None, owner_engine: Engine
) -> None:
    member(owner_engine, email(), "acme")
    assert ask(https).status_code == 200
    [(path, _, body)] = graph_mail.sent
    assert path == f"/v1.0/users/{SENDER}/sendMail"
    message = body["message"]
    assert message["toRecipients"] == [{"emailAddress": {"address": ANN}}]
    assert message["subject"] == "Your Tempa sign-in link"
    outbox = Recorder()
    outbox.sent.append(OutgoingMail(to=ANN, subject=message["subject"], body=message["body"]["content"]))
    link = mailed(outbox, ANN)
    assert len(link.code) == 6 and link.token


def test_an_invite_goes_out_through_graph(
    client: TestClient, graph_mail: FakeGraph, people: dict[str, uuid.UUID]
) -> None:
    response = invite(client, OWNER, "team-data", "developer")
    assert response.status_code == 201 and response.json()["delivered"] is True
    [(_, _, body)] = graph_mail.sent
    assert body["message"]["toRecipients"] == [{"emailAddress": {"address": "new@example.com"}}]
    assert "/invite/tinv_" in body["message"]["body"]["content"]
