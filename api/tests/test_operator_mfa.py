"""Operators prove MFA (TEMPA-173, threat model T-OPS-2).

One phished operator password must not reach every tenant: with `TEMPA_OPERATOR_MFA` on (the default on the
production hosts) an operator's Entra sign-in counts only with proven multi-factor authentication (`amr`
contains `mfa`, or a trusted authentication context in `acrs`). Without it the person is no operator: `/v1/me`
says why, `/v1/operator/...` and the MCP operator tools answer 403 naming the fix. Optionally, deleting or
exporting a tenant also needs a step-up authentication context.

Uses TEMPA-055's two-tenant `world` (tests/test_lifecycle.py).
"""

import base64
import json
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from tempa_api.config import Settings
from tests.auth_helpers import PROD_HOST, PROD_KEK, auth, entra_token
from tests.test_lifecycle import (
    OPERATOR,
    OPERATOR_EMAIL,
    world,  # noqa: F401 (the two-tenant fixture, used through `lifecycle`)
)
from tests.test_mcp_server import call as mcp_call

WITH_MFA = auth(entra_token(OPERATOR_EMAIL, [], extra={"amr": ["pwd", "mfa"]}))
WITH_CONTEXT = auth(entra_token(OPERATOR_EMAIL, [], extra={"acrs": ["c1"]}))
WITH_STEP_UP = auth(entra_token(OPERATOR_EMAIL, [], extra={"amr": ["pwd", "mfa"], "acrs": ["c9"]}))
WITHOUT_MFA = OPERATOR  # amr absent: a password-only sign-in


@pytest.fixture
def lifecycle(request: pytest.FixtureRequest, settings: Settings) -> dict[str, Any]:
    settings.operator_mfa = True
    return cast(dict[str, Any], request.getfixturevalue("world"))


def test_mfa_is_required_on_the_production_hosts_unless_switched_off() -> None:
    assert (
        Settings(
            public_url=f"https://{PROD_HOST}", production_hosts=[PROD_HOST], secrets_kek=PROD_KEK
        ).operator_mfa_required()
        is True
    )
    assert Settings(public_url="https://tempa.dev.example.com").operator_mfa_required() is False
    assert Settings(public_url="https://tempa.dev.example.com", operator_mfa=True).operator_mfa_required()
    assert not Settings(
        public_url=f"https://{PROD_HOST}",
        production_hosts=[PROD_HOST],
        secrets_kek=PROD_KEK,
        operator_mfa=False,
    ).operator_mfa_required()


def test_an_operator_without_mfa_is_refused_with_the_fix(
    client: TestClient, lifecycle: dict[str, Any]
) -> None:
    response = client.get("/v1/operator/tenants", headers=WITHOUT_MFA)
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert "multi-factor" in detail and "sign in again" in detail.lower()


def test_me_says_why_the_console_is_closed(client: TestClient, lifecycle: dict[str, Any]) -> None:
    me = client.get("/v1/me", headers=WITHOUT_MFA).json()
    assert me["operator"] is False
    assert "multi-factor" in me["operator_refused"]
    assert client.get("/v1/me", headers=WITH_MFA).json()["operator_refused"] is None


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/v1/operator/tenants"),
        ("get", "/v1/operator/tenants/acme"),
        ("post", "/v1/operator/tenants/acme/suspend"),
        ("post", "/v1/operator/tenants/acme/export"),
        ("delete", "/v1/operator/tenants/acme?confirm=acme"),
        ("get", "/v1/operator/tenants/acme/support"),
        ("get", "/v1/operator/health"),
    ],
)
def test_every_operator_route_needs_it(
    client: TestClient, lifecycle: dict[str, Any], method: str, path: str
) -> None:
    kwargs: dict[str, Any] = {"headers": WITHOUT_MFA}
    if method in ("post", "patch"):
        kwargs["json"] = {}
    response = client.request(method.upper(), path, **kwargs)
    assert response.status_code == 403, (path, response.text)
    assert "multi-factor" in response.json()["detail"]


def test_the_mcp_operator_tools_refuse_it_too(client: TestClient, lifecycle: dict[str, Any]) -> None:
    token = WITHOUT_MFA["Authorization"].removeprefix("Bearer ")
    for tool, arguments in [
        ("list_all_tenants", {}),
        ("suspend_tenant", {"tenant": "acme"}),
        ("delete_tenant", {"tenant": "acme", "confirm": "acme"}),
    ]:
        ok, text_ = mcp_call(client, token, tool, **arguments)
        assert not ok and "403: " in text_ and "multi-factor" in text_, (tool, text_)


def test_an_operator_with_mfa_keeps_working(client: TestClient, lifecycle: dict[str, Any]) -> None:
    assert client.get("/v1/operator/tenants", headers=WITH_MFA).status_code == 200
    assert client.get("/v1/me", headers=WITH_MFA).json()["operator"] is True
    token = WITH_MFA["Authorization"].removeprefix("Bearer ")
    ok, listed = mcp_call(client, token, "list_all_tenants")
    assert ok and {t["id"] for t in listed["tenants"]} == {"devleaps", "acme"}


def test_a_trusted_authentication_context_proves_it_too(
    client: TestClient, lifecycle: dict[str, Any], settings: Settings
) -> None:
    assert client.get("/v1/operator/tenants", headers=WITH_CONTEXT).status_code == 403
    settings.entra_mfa_auth_contexts = ["c1"]
    assert client.get("/v1/operator/tenants", headers=WITH_CONTEXT).status_code == 200


def test_switched_off_the_old_rule_applies(
    client: TestClient, lifecycle: dict[str, Any], settings: Settings
) -> None:
    settings.operator_mfa = False
    assert client.get("/v1/operator/tenants", headers=WITHOUT_MFA).status_code == 200
    assert client.get("/v1/me", headers=WITHOUT_MFA).json()["operator_refused"] is None


def test_someone_who_is_no_operator_gets_no_mfa_hint(client: TestClient, lifecycle: dict[str, Any]) -> None:
    owner = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
    me = client.get("/v1/me", headers=owner).json()
    assert me["operator"] is False and me["operator_refused"] is None
    response = client.get("/v1/operator/tenants", headers=owner)
    assert response.status_code == 403 and "multi-factor" not in response.json()["detail"]


# --- the optional step-up for destructive actions -----------------------------------------------------------


def claims_challenge(header: str) -> dict[str, Any]:
    value = header.split('claims="', 1)[1].rstrip('"')
    return cast(dict[str, Any], json.loads(base64.b64decode(value)))


def test_without_a_step_up_context_delete_and_export_need_mfa_only(
    client: TestClient, lifecycle: dict[str, Any]
) -> None:
    exported = client.post("/v1/operator/tenants/acme/export", headers=WITH_MFA)
    assert exported.status_code == 200


def test_delete_and_export_ask_for_the_step_up_context(
    client: TestClient, lifecycle: dict[str, Any], settings: Settings
) -> None:
    settings.operator_step_up_auth_context = "c9"
    for method, path in [
        ("POST", "/v1/operator/tenants/acme/export"),
        ("DELETE", "/v1/operator/tenants/acme?confirm=acme"),
    ]:
        response = client.request(method, path, headers=WITH_MFA)
        # 403, not 401: the sign-in is valid, and tempa-web treats a 401 as "signed out".
        assert response.status_code == 403, (path, response.text)
        detail = response.json()["detail"]
        assert "step-up" in detail and "/login?step_up=c9" in detail
        challenge = response.headers["www-authenticate"]
        assert 'error="insufficient_claims"' in challenge
        assert claims_challenge(challenge) == {"access_token": {"acrs": {"essential": True, "value": "c9"}}}
    # The rest of the console needs no step-up.
    assert client.get("/v1/operator/tenants", headers=WITH_MFA).status_code == 200
    assert client.post("/v1/operator/tenants/acme/export", headers=WITH_STEP_UP).status_code == 200


def test_the_step_up_context_is_an_entra_context_id() -> None:
    assert Settings(operator_step_up_auth_context="c25").operator_step_up_auth_context == "c25"
    for bad in ("c0", "c26", "x1", 'c1"'):
        with pytest.raises(ValueError):
            Settings(operator_step_up_auth_context=bad)
