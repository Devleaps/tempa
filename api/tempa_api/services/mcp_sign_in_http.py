"""Outbound HTTP for the per-user sign-in to MCP servers (TEMPA-283): metadata, registration, tokens.

The URLs come from a tenant's config (the endpoint's url) and from what that server answers (its authorization
server, token and registration endpoints), so they are untrusted: the egress rule of Git sources and audit
forwarding (`services/git_url.py`). Only `https://` on port 443, no credentials in the URL, a public host
name; every address it resolves to must be public, and the request goes to the address that was checked (the
name for TLS and `Host`), so a second DNS answer cannot point it inside the cluster. No redirects, no proxy
from the environment, a short timeout and a size limit on answers.

Nothing here logs a request or response body: they carry codes and tokens.
"""

import json
import socket
from dataclasses import dataclass
from typing import Annotated, Any, Protocol
from urllib.parse import urlsplit

import httpx
from fastapi import Depends

from tempa_api.services import git_url
from tempa_api.services.git_url import GitUrl, GitUrlError, Resolver

TIMEOUT_SECONDS = 10.0
MAX_ANSWER_BYTES = 256 * 1024


class UpstreamError(Exception):
    """A URL Tempa may not call, or a server that did not answer usably. Names the host, never a token."""


@dataclass(frozen=True)
class Answer:
    status: int
    body: Any
    """The parsed JSON body, or None when it was not JSON."""


class OAuthHttp(Protocol):
    def get(self, url: str) -> Answer: ...

    def post(
        self,
        url: str,
        *,
        form: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        basic: tuple[str, str] | None = None,
    ) -> Answer: ...


def checked(url: str) -> GitUrl:
    """`url` checked as an https URL (syntax and host, no DNS); UpstreamError when Tempa may not call it."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UpstreamError("not a valid URL") from None
    if parts.scheme != "https" or not parts.hostname:
        raise UpstreamError(f"{parts.hostname or url[:80]}: Tempa only calls https URLs")
    if parts.username is not None or "@" in parts.netloc:
        raise UpstreamError(f"{parts.hostname}: no credentials in the URL")
    if port not in (None, 443):
        raise UpstreamError(f"{parts.hostname}: only port 443 (tempa-api's egress allows no other)")
    try:
        host = git_url.check_host(parts.hostname)
    except GitUrlError as exc:
        raise UpstreamError(str(exc)) from None
    path = parts.path or "/"
    return GitUrl(url, "https", host, None, None, path + (f"?{parts.query}" if parts.query else ""))


class PinnedHttp:
    """The real client: connects to the checked address. `resolver` and `transport`: tests only."""

    def __init__(self, resolver: Resolver = socket.getaddrinfo, transport: httpx.BaseTransport | None = None):
        self.resolver = resolver
        self.transport = transport

    def _send(self, method: str, url: str, **kwargs: Any) -> Answer:
        target = checked(url)
        try:
            address = git_url.resolve(target, self.resolver)
        except GitUrlError as exc:
            raise UpstreamError(str(exc)) from None
        literal = f"[{address}]" if ":" in address else address
        headers = {"Host": target.host, "Accept": "application/json"} | kwargs.pop("headers", {})
        try:
            with httpx.Client(
                timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=False, transport=self.transport
            ) as client:
                response = client.request(
                    method,
                    f"https://{literal}{target.path}",
                    headers=headers,
                    extensions={"sni_hostname": target.host},
                    **kwargs,
                )
        except httpx.HTTPError as exc:
            raise UpstreamError(f"no answer from {target.host} ({type(exc).__name__})") from None
        if len(response.content) > MAX_ANSWER_BYTES:
            raise UpstreamError(f"{target.host} answered with more than {MAX_ANSWER_BYTES} bytes")
        try:
            body = json.loads(response.content) if response.content else None
        except ValueError:
            body = None
        return Answer(response.status_code, body)

    def get(self, url: str) -> Answer:
        return self._send("GET", url)

    def post(
        self,
        url: str,
        *,
        form: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        basic: tuple[str, str] | None = None,
    ) -> Answer:
        kwargs: dict[str, Any] = {}
        if form is not None:
            kwargs["data"] = form
        if json_body is not None:
            kwargs["json"] = json_body
        if basic is not None:
            kwargs["auth"] = httpx.BasicAuth(*basic)
        return self._send("POST", url, **kwargs)


def get_oauth_http() -> OAuthHttp:
    return PinnedHttp()


OAuthHttpDep = Annotated[OAuthHttp, Depends(get_oauth_http)]
