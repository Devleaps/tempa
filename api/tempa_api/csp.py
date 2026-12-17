"""The Content-Security-Policy of tempa-api's own HTML pages (TEMPA-175, threat model T-WEB-7).

The device page, the sign-in choices, the e-mail and signup forms and the MCP consent have no script, so their
policy allows none: only their inline style, their own images and forms that go to Tempa or a sign-in
provider. `form-action` also applies to the redirects after a submit, which is why the providers are listed
and why the MCP consent adds the client's redirect URI. JSON answers get the same policy; it costs nothing
there.

`TEMPA_CSP_MODE` (docs/web.md, "Content-Security-Policy"): `report-only` (the default, the first step) sends
the policy as `Content-Security-Policy-Report-Only` and enforces only `BASELINE`; `enforce` enforces all
of it.
"""

from collections.abc import Iterable
from urllib.parse import urlsplit

from tempa_api.auth.oidc import ENTRA_LOGIN
from tempa_api.auth.providers import GITHUB_AUTHORIZE, GOOGLE_AUTHORIZE
from tempa_api.config import Settings

BASELINE = "frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
"""Enforced in every mode: report-only cannot set frame-ancestors, and these never break a page."""


def origin(url: str) -> str | None:
    """`scheme://host[:port]` of an http(s) URL, else None."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc or "@" in parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


SIGN_IN_ORIGINS = tuple(
    o for o in (origin(u) for u in (ENTRA_LOGIN, GOOGLE_AUTHORIZE, GITHUB_AUTHORIZE)) if o
)


def page_policy(settings: Settings, *, form_targets: Iterable[str] = ()) -> str:
    """The full policy; `form_targets` are further URLs a page's forms may end at (the MCP client)."""
    own = origin(settings.public_url)
    web = origin(settings.web_url)
    extra = [web] if web and web != own else []
    extra += [o for o in (origin(t) for t in form_targets) if o]
    # The OIDC provider's sign-in page (TEMPA-336) lives at its issuer's origin (Keycloak, Authentik, Okta).
    oidc = origin(settings.oidc_issuer) if settings.oidc_enabled() and settings.oidc_issuer else None
    targets = ["'self'", *extra, *SIGN_IN_ORIGINS, *([oidc] if oidc else [])]
    return "; ".join(
        [
            "default-src 'none'",
            "style-src 'unsafe-inline'",
            "img-src 'self'",
            f"form-action {' '.join(dict.fromkeys(targets))}",
            "frame-ancestors 'none'",
            "base-uri 'none'",
            "object-src 'none'",
        ]
    )


def headers(settings: Settings, *, form_targets: Iterable[str] = ()) -> dict[str, str]:
    """The CSP headers of one answer in the configured mode."""
    policy = page_policy(settings, form_targets=form_targets)
    if settings.csp_mode == "enforce":
        return {"Content-Security-Policy": policy}
    return {"Content-Security-Policy": BASELINE, "Content-Security-Policy-Report-Only": policy}
