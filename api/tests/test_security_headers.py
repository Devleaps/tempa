"""Browser hardening headers on every tempa-api answer (TEMPA-129, threat model T-WEB-3), and the
Content-Security-Policy of tempa-api's own HTML pages (TEMPA-175, T-WEB-7).

tempa-api serves HTML of its own: the device page, the sign-in choices, the e-mail sign-in form, the signup
form and the MCP consent. A page that approves a device or a sign-in must not render inside another site's
frame (clickjacking), no answer may be sniffed into another content type, and none of the pages runs script:
their policy allows none.
"""

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from tempa_api import csp
from tempa_api.config import Settings, get_settings
from tempa_api.main import create_app
from tempa_api.security_headers import SECURITY_HEADERS, SecurityHeadersMiddleware


def app_client(settings: Settings | None = None) -> TestClient:
    app = create_app()
    chosen = settings or Settings()
    app.dependency_overrides[get_settings] = lambda: chosen
    return TestClient(app)


def directives(policy: str) -> dict[str, list[str]]:
    parts = [part.split() for part in policy.split(";") if part.strip()]
    return {words[0]: words[1:] for words in parts}


@pytest.mark.parametrize("path", ["/healthz", "/device", "/.well-known/tempa.json"])
def test_every_answer_refuses_framing_and_sniffing(path: str) -> None:
    response = app_client().get(path)
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("path", ["/healthz", "/device", "/v1/no-such-endpoint"])
def test_every_answer_keeps_browsers_on_https(path: str) -> None:
    """TEMPA-230: HSTS for a year, subdomains included."""
    response = app_client().get(path)
    assert response.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"


def test_an_error_answer_has_them_too() -> None:
    response = app_client().get("/v1/no-such-endpoint")
    assert response.status_code == 404
    assert response.headers["x-frame-options"] == "DENY"
    assert "content-security-policy" in response.headers


def test_a_route_that_sets_its_own_value_keeps_it() -> None:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/own")
    def own() -> PlainTextResponse:
        return PlainTextResponse("x", headers={"Content-Security-Policy": "default-src 'none'"})

    response = TestClient(app).get("/own")
    assert response.headers["content-security-policy"] == "default-src 'none'"
    assert response.headers.get_list("content-security-policy") == ["default-src 'none'"]
    assert response.headers["x-frame-options"] == "DENY"


def test_the_headers_are_the_documented_set() -> None:
    assert {k.lower() for k in SECURITY_HEADERS} == {
        "x-frame-options",
        "x-content-type-options",
        "referrer-policy",
        "strict-transport-security",
    }


# --- the Content-Security-Policy (TEMPA-175) ----------------------------------------------------------------


def test_the_pages_policy_allows_no_script_and_forms_only_to_tempa_and_the_sign_in_providers() -> None:
    settings = Settings(public_url="https://tempa.example.com", web_url="https://tempa.example.com")
    policy = directives(csp.page_policy(settings))
    assert policy["default-src"] == ["'none'"]
    assert "script-src" not in policy  # falls back to default-src 'none': no script at all
    assert policy["style-src"] == ["'unsafe-inline'"]
    assert policy["img-src"] == ["'self'"]
    assert policy["frame-ancestors"] == ["'none'"]
    assert policy["base-uri"] == ["'none'"]
    assert policy["object-src"] == ["'none'"]
    assert policy["form-action"] == [
        "'self'",
        "https://login.microsoftonline.com",
        "https://accounts.google.com",
        "https://github.com",
    ]


def test_tempa_web_on_another_origin_is_a_form_target_too() -> None:
    settings = Settings(public_url="http://127.0.0.1:8000", web_url="http://127.0.0.1:3100/")
    assert "http://127.0.0.1:3100" in directives(csp.page_policy(settings))["form-action"]


def test_a_page_can_add_where_its_form_returns_to() -> None:
    policy = csp.page_policy(Settings(), form_targets=["http://localhost:33418/callback?x=1", "not a url"])
    targets = directives(policy)["form-action"]
    assert "http://localhost:33418" in targets
    assert not any("not" in t or "callback" in t for t in targets)


def test_report_only_is_the_default_and_framing_stays_refused() -> None:
    headers = csp.headers(Settings())
    assert headers["Content-Security-Policy"] == csp.BASELINE
    assert headers["Content-Security-Policy-Report-Only"] == csp.page_policy(Settings())
    assert csp.BASELINE == "frame-ancestors 'none'; object-src 'none'; base-uri 'none'"


def test_enforce_sends_the_whole_policy() -> None:
    settings = Settings(csp_mode="enforce")
    assert csp.headers(settings) == {"Content-Security-Policy": csp.page_policy(settings)}


def test_another_mode_does_not_start() -> None:
    with pytest.raises(ValueError):
        Settings(csp_mode="off")


def test_the_pages_send_it_enforced() -> None:
    response = app_client(Settings(csp_mode="enforce")).get("/device")
    assert response.status_code == 200
    assert "<script" not in response.text
    policy = directives(response.headers["content-security-policy"])
    assert policy["default-src"] == ["'none'"]
    assert "content-security-policy-report-only" not in response.headers


def test_the_pages_send_it_reported_by_default() -> None:
    response = app_client().get("/device")
    assert response.headers["content-security-policy"] == csp.BASELINE
    assert directives(response.headers["content-security-policy-report-only"])["default-src"] == ["'none'"]


def test_the_api_docs_keep_only_the_baseline() -> None:
    """FastAPI's own /docs load Swagger UI from a CDN; they are not routed to tempa-api in the clusters."""
    response = app_client(Settings(csp_mode="enforce")).get("/docs")
    assert response.headers["content-security-policy"] == csp.BASELINE
