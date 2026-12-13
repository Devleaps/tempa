"""Outgoing e-mail (TEMPA-064, TEMPA-063): one small interface, transports chosen by settings.

A `MailTransport` sends an `OutgoingMail`. `TEMPA_MAIL_TRANSPORT` picks the transport:

- `none` (the default): nothing is sent. Callers then hand the content to the person who asked for it (an
  invite returns its accept link to the inviting admin, who shares it). The e-mail sign-in is off.
- `console`: development. The mail, link included, is written to the API log at INFO by the `tempa.mail`
  logger, and nowhere else. Other log lines never carry a mail's secret link.
- `smtp`: a relay (`TEMPA_SMTP_*`, docs/operations.md "Outgoing mail (SMTP)"): STARTTLS by default (refused
  when the server does not offer it) or implicit TLS, the user and password from the vault, one connection per
  mail with a timeout. Neither the password nor the mail's content is ever logged.
- `graph` (TEMPA-196): Microsoft Graph, app-only (`TEMPA_GRAPH_*`, docs/operations.md "Outgoing mail
  (Microsoft Graph)"): a client-credentials token, cached until shortly before it expires, and `sendMail` as
  the mailbox in `TEMPA_MAIL_FROM`. Neither the secret, the token nor the content is ever logged; a failure
  names Graph's status and error code only.

Tests never send mail: they use `none`, `console`, a recording transport through the `get_mail_transport`
dependency, `SmtpTransport` against a fake server on localhost, or `GraphTransport` against a fake Graph
behind an `httpx.MockTransport`.
"""

import logging
import re
import smtplib
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from typing import Annotated, Any, Protocol
from urllib.parse import quote

import httpx
from fastapi import Depends

from tempa_api.config import Settings, SettingsDep, graph_mailbox

log = logging.getLogger("tempa.mail")


@dataclass(frozen=True)
class OutgoingMail:
    to: str
    subject: str
    body: str
    """Plain text."""


class MailError(Exception):
    """The transport could not send the mail. The message names the failure, never a credential."""


class MailTransport(Protocol):
    name: str

    def send(self, mail: OutgoingMail, sender: str) -> None:
        """Send or raise MailError."""


class ConsoleTransport:
    """Development: the mail goes to the API log (INFO), so the link can be copied from there."""

    name = "console"

    def send(self, mail: OutgoingMail, sender: str) -> None:
        log.info("mail from %s to %s: %s\n%s", sender, mail.to, mail.subject, mail.body)


def message(mail: OutgoingMail, sender: str) -> EmailMessage:
    """The MIME message: plain text, marked as sent automatically (no out-of-office replies)."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = mail.to
    msg["Subject"] = mail.subject
    msg["Date"] = formatdate(usegmt=True)
    domain = parseaddr(sender)[1].rpartition("@")[2]
    msg["Message-ID"] = make_msgid(domain=domain or None)
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(mail.body)
    return msg


@dataclass
class SmtpTransport:
    """SMTP submission (TEMPA-063): `starttls` (587), `tls` (465) or `none` (a local relay without a password;
    the settings refuse a password over `none`)."""

    host: str
    port: int = 587
    security: str = "starttls"
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    timeout: float = 10.0
    context: Callable[[], ssl.SSLContext] = field(default=ssl.create_default_context, repr=False)
    """The TLS context factory: verifies the server's certificate chain and name (tests trust their own)."""
    name: str = "smtp"

    def send(self, mail: OutgoingMail, sender: str) -> None:
        msg = message(mail, sender)
        try:
            client = self._connect()
            try:
                client.ehlo()
                if self.security == "starttls":
                    # SMTPNotSupportedError when the server does not offer it: never fall back to clear text.
                    client.starttls(context=self.context())
                    client.ehlo()
                if self.username:
                    client.login(self.username, self.password or "")
                client.send_message(msg)
            finally:
                try:
                    client.quit()
                except (smtplib.SMTPException, OSError):
                    client.close()
        except smtplib.SMTPResponseException as exc:
            # The server's code only: its text may echo what was sent.
            raise MailError(
                f"SMTP {self.host}:{self.port} refused ({type(exc).__name__} {exc.smtp_code})"
            ) from None
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(f"SMTP {self.host}:{self.port} failed ({type(exc).__name__})") from None

    def _connect(self) -> smtplib.SMTP:
        if self.security == "tls":
            return smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=self.context())
        return smtplib.SMTP(self.host, self.port, timeout=self.timeout)


LOGIN_URL = "https://login.microsoftonline.com"
GRAPH_URL = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"
TOKEN_MARGIN_SECONDS = 300.0
"""A cached token is replaced this long before it expires (Entra's app tokens last about an hour)."""
TOKEN_MAX_SECONDS = 24 * 3600.0
"""The longest a token is ever kept, whatever the token endpoint says."""
_ERROR_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")


def _error_code(response: httpx.Response) -> str:
    """The error code of an error answer: Graph's `error.code` (`ErrorAccessDenied`) or Entra's `error`
    (`invalid_client`) with its first AADSTS number. Untrusted, so only short token-like values and never the
    message, which may echo what was sent. Pure."""
    try:
        body = response.json()
    except ValueError:
        return "-"
    if not isinstance(body, dict):
        return "-"
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    text = code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else "-"
    numbers = body.get("error_codes")
    if isinstance(numbers, list) and numbers and type(numbers[0]) is int and 0 < numbers[0] < 10**9:
        text += f" AADSTS{numbers[0]}"
    return text


def _token_from(response: httpx.Response) -> tuple[str, float]:
    """The access token and its lifetime in seconds from the token endpoint's answer (untrusted)."""
    try:
        body = response.json()
    except ValueError:
        body = None
    token = body.get("access_token") if isinstance(body, dict) else None
    lifetime = body.get("expires_in") if isinstance(body, dict) else None
    if isinstance(lifetime, str) and lifetime.isascii() and lifetime.isdigit():
        lifetime = int(lifetime)
    if not isinstance(token, str) or not token or type(lifetime) is not int:
        raise MailError(f"Graph token answer without a token ({response.status_code})")
    return token, min(float(lifetime), TOKEN_MAX_SECONDS)


def send_mail_body(mail: OutgoingMail) -> dict[str, Any]:
    """Graph's `sendMail` request: plain text, not kept in Sent Items, and no automatic replies (Graph only
    takes `X-` headers, so `X-Auto-Response-Suppress` stands in for SMTP's `Auto-Submitted`). Pure."""
    return {
        "message": {
            "subject": mail.subject,
            "body": {"contentType": "Text", "content": mail.body},
            "toRecipients": [{"emailAddress": {"address": mail.to}}],
            "internetMessageHeaders": [{"name": "X-Auto-Response-Suppress", "value": "All"}],
        },
        "saveToSentItems": False,
    }


class GraphTransport:
    """Microsoft Graph, app-only (TEMPA-196): client credentials for a token, `sendMail` as the sender's
    mailbox. One instance per configuration keeps the token until `TOKEN_MARGIN_SECONDS` before it expires;
    the lock makes concurrent senders share one token request. `transport` and `clock` are for tests."""

    name = "graph"

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        *,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.timeout = timeout
        self._client_secret = client_secret
        self._clock = clock
        self._client = httpx.Client(timeout=timeout, transport=transport)
        self._lock = threading.Lock()
        self._token: str | None = None
        self._renew_at = 0.0

    def __repr__(self) -> str:
        return f"GraphTransport(tenant_id={self.tenant_id!r}, client_id={self.client_id!r})"

    def send(self, mail: OutgoingMail, sender: str) -> None:
        mailbox = graph_mailbox(sender)
        if mailbox is None:
            raise MailError("Graph: the sender is not a mailbox address")
        token = self._access_token()
        request = self._client.build_request(
            "POST",
            f"{GRAPH_URL}/users/{quote(mailbox, safe='@')}/sendMail",
            json=send_mail_body(mail),
            headers={"Authorization": f"Bearer {token}"},
        )
        response = self._send("sendMail", request)
        if response.status_code == 401:
            self._forget(token)
        if not response.is_success:
            raise MailError(f"Graph sendMail refused ({response.status_code} {_error_code(response)})")

    def _access_token(self) -> str:
        with self._lock:
            if self._token is not None and self._clock() < self._renew_at:
                return self._token
            request = self._client.build_request(
                "POST",
                f"{LOGIN_URL}/{quote(self.tenant_id, safe='')}/oauth2/v2.0/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self._client_secret,
                    "scope": GRAPH_SCOPE,
                },
            )
            response = self._send("token", request)
            if not response.is_success:
                raise MailError(f"Graph token refused ({response.status_code} {_error_code(response)})")
            token, lifetime = _token_from(response)
            self._token = token
            self._renew_at = self._clock() + lifetime - TOKEN_MARGIN_SECONDS
            return token

    def _forget(self, token: str) -> None:
        """Graph no longer takes this token (revoked, the secret rotated): the next mail fetches another."""
        with self._lock:
            if self._token == token:
                self._token = None

    def _send(self, stage: str, request: httpx.Request) -> httpx.Response:
        try:
            return self._client.send(request)
        except httpx.HTTPError as exc:
            raise MailError(f"Graph {stage} failed ({type(exc).__name__})") from None


_graph_transports: dict[tuple[str, str, str, float], GraphTransport] = {}
_graph_lock = threading.Lock()


def graph_transport(settings: Settings) -> GraphTransport | None:
    """The Graph transport for these settings, one per configuration so its token is reused across mails."""
    secret = settings.graph_client_secret.get_secret_value() if settings.graph_client_secret else ""
    if not (settings.graph_tenant_id and settings.graph_client_id and secret):
        return None
    key = (settings.graph_tenant_id, settings.graph_client_id, secret, settings.graph_timeout_seconds)
    with _graph_lock:
        if key not in _graph_transports:
            _graph_transports[key] = GraphTransport(
                settings.graph_tenant_id,
                settings.graph_client_id,
                secret,
                timeout=settings.graph_timeout_seconds,
            )
        return _graph_transports[key]


def transport_for(settings: Settings) -> MailTransport | None:
    """The configured transport, or None when mail is off (`TEMPA_MAIL_TRANSPORT=none`)."""
    if settings.mail_transport == "console":
        return ConsoleTransport()
    if settings.mail_transport == "graph":
        return graph_transport(settings)
    if settings.mail_transport == "smtp" and settings.smtp_host:
        password = settings.smtp_password.get_secret_value() if settings.smtp_password else None
        return SmtpTransport(
            host=settings.smtp_host,
            port=settings.smtp_port,
            security=settings.smtp_security,
            username=settings.smtp_username or None,
            password=password,
            timeout=settings.smtp_timeout_seconds,
        )
    return None


def get_mail_transport(settings: SettingsDep) -> MailTransport | None:
    return transport_for(settings)


MailTransportDep = Annotated[MailTransport | None, Depends(get_mail_transport)]
