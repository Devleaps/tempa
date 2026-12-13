"""Browser hardening headers on every answer (TEMPA-129, docs/security/threat-model.md T-WEB-3).

tempa-api serves HTML of its own (the device page, the sign-in choices, the e-mail sign-in form, the MCP
consent): none of it may render in another site's frame, where a hidden "Approve" button could be clicked for
the person (clickjacking), and none of it runs script (the Content-Security-Policy of `tempa_api.csp`,
TEMPA-175). JSON answers get the same headers; they cost nothing there. A route that sets one of these headers
itself keeps its own value.
"""

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tempa_api import csp
from tempa_api.config import Settings, get_settings

SECURITY_HEADERS: dict[str, str] = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # TEMPA-230: https only, for a year, subdomains included. Browsers ignore it on plain http (local dev).
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
}
_ENCODED = [(name.lower().encode(), value.encode()) for name, value in SECURITY_HEADERS.items()]

API_DOCS = ("/docs", "/redoc")
"""FastAPI's own API docs load Swagger UI from a CDN; they keep only `csp.BASELINE`. The clusters do not route
them to tempa-api (docs/web.md, "Domain and naming")."""


def _settings(scope: Scope) -> Settings:
    """The settings the routes see, including a test's override of `get_settings`."""
    app = scope.get("app")
    override = app.dependency_overrides.get(get_settings) if isinstance(app, FastAPI) else None
    found = (override or get_settings)()
    assert isinstance(found, Settings)
    return found


def _csp(scope: Scope) -> list[tuple[bytes, bytes]]:
    path = str(scope.get("path", ""))
    if path.startswith(API_DOCS):
        values = {"Content-Security-Policy": csp.BASELINE}
    else:
        values = csp.headers(_settings(scope))
    return [(name.lower().encode(), value.encode()) for name, value in values.items()]


class SecurityHeadersMiddleware:
    """Adds `SECURITY_HEADERS` and the CSP to every HTTP response that does not set them itself (pure ASGI, so
    streamed answers such as the tenant export pass through unchanged)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        added = _ENCODED + _csp(scope)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                if b"content-security-policy" in present or b"content-security-policy-report-only" in present:
                    # A route with a policy of its own (the MCP consent) sets both of its CSP headers.
                    present |= {b"content-security-policy", b"content-security-policy-report-only"}
                headers.extend((name, value) for name, value in added if name not in present)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
