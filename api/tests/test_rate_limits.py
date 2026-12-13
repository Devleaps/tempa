"""Rate limits per tenant, per device and per client address (TEMPA-056)."""

import logging
import uuid
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session
from starlette.requests import Request

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, Tenant, User
from tempa_api.ratelimit import (
    Limit,
    RateLimiter,
    TenantOverrides,
    client_address,
    overrides_by_name,
    tenant_limits,
)
from tempa_api.routes.device import get_code_exchanger
from tempa_api.services.tenant_settings import stored_platform
from tempa_api.telemetry.issue import ingest_per_minute_of
from tempa_api.telemetry.token import verify
from tests.auth_helpers import auth, entra_token
from tests.test_mcp_server import OWNER, call
from tests.test_policy_engine import event
from tests.test_signed_profiles import TEST_KEY
from tests.test_telemetry_token import SECRET as TOKEN_SECRET
from tests.test_tenant_isolation import (
    SECRET,
    SIDES,
    world,  # noqa: F401 (the two-tenant fixture, used through two_tenants)
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def tenant(name: str, subject: str, per_minute: int) -> Limit:
    return Limit(name, "tenant", subject, per_minute, subject)


def device(name: str, subject: str, per_minute: int, of: str = "acme") -> Limit:
    return Limit(name, "device", subject, per_minute, of)


# --- the limiter ----------------------------------------------------------------------------------------


def test_one_tenant_at_its_limit_does_not_affect_another() -> None:
    limiter = RateLimiter(Clock())
    for _ in range(3):
        assert limiter.admit([tenant("decide", "acme", 3)]) is None
    refused = limiter.admit([tenant("decide", "acme", 3)])
    assert refused is not None and refused.limit.subject == "acme"
    assert limiter.admit([tenant("decide", "devleaps", 3)]) is None
    # Another limit of the same tenant is another bucket.
    assert limiter.admit([tenant("profile", "acme", 3)]) is None


def test_one_device_cannot_use_up_its_tenant() -> None:
    limiter = RateLimiter(Clock())
    noisy = [tenant("decide", "acme", 5), device("decide_device", "laptop-1", 2)]
    quiet = [tenant("decide", "acme", 5), device("decide_device", "laptop-2", 2)]
    assert limiter.admit(noisy) is None
    assert limiter.admit(noisy) is None
    for _ in range(10):
        refused = limiter.admit(noisy)
        assert refused is not None and refused.limit.scope == "device"
    # The refused requests took nothing from the tenant: the other device still has its own share.
    assert limiter.admit(quiet) is None
    assert limiter.admit(quiet) is None
    # And the tenant's limit still caps all its devices together (2 + 2 + 1 = 5).
    assert limiter.admit([tenant("decide", "acme", 5), device("decide_device", "laptop-3", 2)]) is None
    refused = limiter.admit([tenant("decide", "acme", 5), device("decide_device", "laptop-4", 2)])
    assert refused is not None and refused.limit.scope == "tenant"


def test_retry_after_is_the_time_until_the_request_fits() -> None:
    clock = Clock()
    limiter = RateLimiter(clock)
    for _ in range(6):
        assert limiter.admit([tenant("heartbeat", "acme", 6)]) is None  # one every 10 s
    refused = limiter.admit([tenant("heartbeat", "acme", 6)])
    assert refused is not None and refused.retry_after == 10
    clock.now += 4
    refused = limiter.admit([tenant("heartbeat", "acme", 6)])
    assert refused is not None and refused.retry_after == 6
    clock.now += 6
    assert limiter.admit([tenant("heartbeat", "acme", 6)]) is None


def test_the_longest_wait_wins() -> None:
    limiter = RateLimiter(Clock())
    both = [tenant("decide", "acme", 60), device("decide_device", "laptop", 1)]
    assert limiter.admit(both) is None
    for _ in range(59):
        assert limiter.admit([tenant("decide", "acme", 60)]) is None
    refused = limiter.admit(both)  # the tenant's bucket is back in a second, the device's in a minute
    assert refused is not None
    assert (refused.limit.scope, refused.retry_after) == ("device", 60)


def test_zero_turns_a_limit_off() -> None:
    limiter = RateLimiter(Clock())
    for _ in range(100):
        assert limiter.admit([tenant("decide", "acme", 0), device("decide_device", "laptop", 0)]) is None
    assert len(limiter) == 0


def test_full_buckets_are_forgotten_so_addresses_cannot_pile_up() -> None:
    clock = Clock()
    limiter = RateLimiter(clock, sweep_every=60)
    for i in range(100):
        limiter.admit([Limit("device_code", "ip", f"10.0.0.{i}", 60)])
    assert len(limiter) == 100
    clock.now += 30
    limiter.admit([Limit("device_code", "ip", "10.0.1.1", 1)])  # empty now, full again in a minute
    assert len(limiter) == 101  # no sweep yet
    clock.now += 30
    limiter.admit([Limit("device_code", "ip", "10.0.1.2", 60)])
    # The 10.0.0.x buckets refilled long ago and are gone; 10.0.1.1 is half full and stays.
    assert len(limiter) == 2


def test_hits_are_logged_once_a_minute_per_bucket_without_personal_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = Clock()
    limiter = RateLimiter(clock, log_every=60, sweep_every=3600)
    laptop = str(uuid.uuid4())
    limits = [tenant("decide", "acme", 100), device("decide_device", laptop, 1)]
    with caplog.at_level(logging.WARNING, logger="tempa_api.ratelimit"):
        limiter.admit(limits)
        for _ in range(5):
            limiter.admit(limits)
        clock.now += 30
        limiter.admit(limits)  # refilled half a token: refused, not logged
        clock.now += 30
        limiter.admit(limits)  # refilled: admitted
        limiter.admit(limits)  # refused and logged again, with the refusals since the last line
        limiter.admit([Limit("device_code", "ip", "203.0.113.7", 1)])
        limiter.admit([Limit("device_code", "ip", "203.0.113.7", 1)])
    lines = [r for r in caplog.records if r.name == "tempa_api.ratelimit"]
    assert [r.getMessage() for r in lines] == [
        "rate limit hit: limit=decide_device scope=device tenant=acme per_minute=1 retry_after=60 refused=1",
        "rate limit hit: limit=decide_device scope=device tenant=acme per_minute=1 retry_after=60 refused=6",
        "rate limit hit: limit=device_code scope=ip tenant=- per_minute=1 retry_after=60 refused=1",
    ]
    assert lines[0].rate_limit == {  # type: ignore[attr-defined]
        "limit": "decide_device",
        "scope": "device",
        "tenant": "acme",
        "per_minute": 1,
        "retry_after": 60,
        "refused": 1,
    }
    assert laptop not in caplog.text and "203.0.113.7" not in caplog.text
    assert limiter.refusals == {("decide_device", "device"): 7, ("device_code", "ip"): 1}


# --- defaults and overrides -----------------------------------------------------------------------------


def test_tenant_overrides_are_typed_platform_settings() -> None:
    stored = stored_platform({"limits": {"decide_per_minute": 50, "decide_device_per_minute": 0}})
    assert overrides_by_name(stored.limits) == {"decide": 50, "decide_device": 0}
    assert overrides_by_name(stored_platform({}).limits) == {}
    # Anything malformed counts as unset (the installation's defaults), never as an error.
    for bad in (
        "many",
        {"profile_per_minute": -1},
        {"heartbeat_per_minute": True},
        {"mcp_per_minute": "10"},
        {"mcp_session": 5},
        {"device_code_ip_per_minute": 5},  # the per-address limits have no override
    ):
        assert stored_platform({"limits": bad, "feature_flags": {"x": True}}).limits is None


def test_a_tenant_cannot_change_its_own_limits_but_sees_them(
    client: TestClient, db: Session, published: ConfigVersion
) -> None:
    devleaps = db.get(Tenant, "devleaps")
    assert devleaps is not None
    devleaps.platform_settings = {"limits": {"decide_per_minute": 20000}}
    db.commit()
    refused = client.patch(
        "/v1/tenant/settings", json={"limits": {"decide_per_minute": 99999}}, headers=auth(OWNER)
    )
    assert refused.status_code == 422
    body = client.get("/v1/tenant/settings", headers=auth(OWNER)).json()
    assert body["platform"]["limits"] == {"decide_per_minute": 20000}
    assert body["sources"]["limits"] == "tenant"
    assert "limits" not in body["editable"]


def test_limits_for_a_request_take_the_override_else_the_default() -> None:
    settings = Settings(limit_decide_per_minute=100, limit_decide_device_per_minute=10)
    limits = tenant_limits(
        "decide", tenant="acme", device="laptop", settings=settings, overrides={"decide_device": 3}
    )
    assert [(lim.name, lim.scope, lim.subject, lim.per_minute, lim.tenant) for lim in limits] == [
        ("decide", "tenant", "acme", 100, "acme"),
        ("decide_device", "device", "laptop", 3, "acme"),
    ]
    # Only decide and profile have a per-device limit; without a device only the tenant's applies.
    assert (
        len(tenant_limits("heartbeat", tenant="acme", device="laptop", settings=settings, overrides={})) == 1
    )
    assert len(tenant_limits("profile", tenant="acme", device=None, settings=settings, overrides={})) == 1


def test_the_ingest_override_comes_from_the_platform_limits_first() -> None:
    legacy = {"telemetry": {"ingest_per_minute": 7}}  # TEMPA-054's key, in the config-owned settings
    assert ingest_per_minute_of({}, {"ingest_per_minute": 5}) == 5
    assert ingest_per_minute_of(legacy, {"ingest_per_minute": 5}) == 5
    assert ingest_per_minute_of(legacy, {"decide_per_minute": 5}) == 7
    assert ingest_per_minute_of(legacy) == 7
    assert ingest_per_minute_of({}, None) is None


def test_the_ingest_override_reaches_the_telemetry_token(
    client: TestClient, settings: Settings, db: Session, devices: list[str]
) -> None:
    settings.telemetry_token_secret = SecretStr(TOKEN_SECRET)
    devleaps = db.get(Tenant, "devleaps")
    assert devleaps is not None
    devleaps.platform_settings = {"limits": {"ingest_per_minute": 50000}}
    db.commit()
    body = client.post("/v1/telemetry/token", json={}, headers=auth(devices[0])).json()
    claims = verify(body["token"], secret=TOKEN_SECRET, issuer="https://tempa.test")
    assert claims.ingest_per_minute == 50000


class FakeSession:
    def __init__(self) -> None:
        self.settings: dict[str, Any] = {"limits": {"decide_per_minute": 5}}
        self.reads = 0

    def scalar(self, _: object) -> dict[str, Any]:
        self.reads += 1
        return self.settings


def test_overrides_are_cached_for_a_minute() -> None:
    clock = Clock()
    overrides = TenantOverrides(clock, ttl=60)
    session = FakeSession()
    assert overrides.of(cast(Session, session), "acme") == {"decide": 5}
    session.settings = {"limits": {"decide_per_minute": 9}}
    clock.now += 59
    assert overrides.of(cast(Session, session), "acme") == {"decide": 5}
    clock.now += 1
    assert overrides.of(cast(Session, session), "acme") == {"decide": 9}
    assert session.reads == 2


# --- client address -------------------------------------------------------------------------------------


def request(peer: str, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


def test_the_address_is_the_hop_our_proxy_added_never_the_first() -> None:
    # Traefik appends the address it saw; whatever the client wrote comes before it.
    assert client_address(request("10.1.0.5", "203.0.113.7"), 1) == "203.0.113.7"
    assert client_address(request("10.1.0.5", "6.6.6.6, 203.0.113.7"), 1) == "203.0.113.7"
    assert client_address(request("10.1.0.5", "6.6.6.6, 203.0.113.7, 10.2.0.1"), 2) == "203.0.113.7"
    # No proxy in front (or fewer hops than configured): the peer address.
    assert client_address(request("198.51.100.1"), 1) == "198.51.100.1"
    assert client_address(request("198.51.100.1", "6.6.6.6"), 0) == "198.51.100.1"
    assert client_address(request("198.51.100.1", "6.6.6.6"), 2) == "198.51.100.1"


def test_ipv6_counts_per_64() -> None:
    a = client_address(request("10.1.0.5", "2001:db8:1:2:aaaa::1"), 1)
    b = client_address(request("10.1.0.5", "2001:db8:1:2:bbbb::9"), 1)
    assert a == b == "2001:db8:1:2::/64"
    assert client_address(request("::ffff:203.0.113.7"), 1) == "203.0.113.7"


# --- routes: decide, profile, heartbeat, MCP session ----------------------------------------------------


def device_token(settings: Settings, db: Session, device_id: uuid.UUID) -> str:
    found = db.get(Device, device_id)
    assert found is not None
    user = db.get(User, found.user_id)
    assert user is not None
    return issue_access_token(settings, user_id=user.id, device_id=found.id, tenant_id=user.tenant_id)


@pytest.fixture
def devices(client: TestClient, settings: Settings, db: Session, published: ConfigVersion) -> list[str]:
    """Two devices of one developer in the home tenant."""
    settings.token_secret = SECRET
    me = client.get("/v1/me", headers=auth(entra_token("dev@example.com", ["grp-platform"]))).json()
    tokens = []
    for name in ("laptop", "desktop"):
        d = Device(user_id=uuid.UUID(me["user_id"]), name=name)
        db.add(d)
        db.commit()
        tokens.append(device_token(settings, db, d.id))
    return tokens


@pytest.fixture
def two_tenants(request: pytest.FixtureRequest) -> dict[str, Any]:
    """devleaps and acme, each with a live config and a developer's device (test_tenant_isolation.py)."""
    return cast(dict[str, Any], request.getfixturevalue("world"))


def decide(client: TestClient, token: str) -> Any:
    body = event("Bash", {"command": "git status"}).model_dump(mode="json")
    return client.post("/v1/decide", json=body, headers=auth(token))


def test_decide_over_the_device_limit_is_429_with_retry_after_and_the_other_device_goes_on(
    client: TestClient, settings: Settings, devices: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    settings.limit_decide_device_per_minute = 2
    laptop, desktop = devices
    assert decide(client, laptop).status_code == 200
    assert decide(client, laptop).status_code == 200
    with caplog.at_level(logging.WARNING, logger="tempa_api.ratelimit"):
        refused = decide(client, laptop)
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "30"
    assert refused.json()["detail"] == (
        "Too many requests: the decide_device limit for this device is used up, retry in 30 s"
    )
    assert decide(client, desktop).status_code == 200
    assert "limit=decide_device scope=device tenant=devleaps" in caplog.text
    assert "dev@example.com" not in caplog.text


def test_decide_tenant_limit_caps_all_its_devices(
    client: TestClient, settings: Settings, devices: list[str]
) -> None:
    settings.limit_decide_per_minute = 3
    laptop, desktop = devices
    assert [decide(client, t).status_code for t in (laptop, desktop, laptop, desktop)] == [200, 200, 200, 429]


def test_one_tenant_over_its_limit_leaves_the_other_alone(
    client: TestClient, settings: Settings, db: Session, two_tenants: dict[str, Any]
) -> None:
    settings.limit_decide_per_minute = 2
    tokens = {t: device_token(settings, db, two_tenants["devices"][t]) for t in SIDES}
    assert [decide(client, tokens["acme"]).status_code for _ in range(3)] == [200, 200, 429]
    assert [decide(client, tokens["devleaps"]).status_code for _ in range(2)] == [200, 200]


def test_a_tenant_override_beats_the_default(
    client: TestClient, settings: Settings, db: Session, two_tenants: dict[str, Any]
) -> None:
    settings.limit_heartbeat_per_minute = 1
    acme = db.get(Tenant, "acme")
    assert acme is not None
    acme.platform_settings = {**acme.platform_settings, "limits": {"heartbeat_per_minute": 3}}
    db.commit()
    tokens = {t: device_token(settings, db, two_tenants["devices"][t]) for t in SIDES}
    beat = {"cli_version": "0.1.0"}

    def beats(t: str) -> list[int]:
        return [
            client.post("/v1/heartbeat", json=beat, headers=auth(tokens[t])).status_code for _ in range(4)
        ]

    assert beats("acme") == [200, 200, 200, 429]
    assert beats("devleaps") == [200, 429, 429, 429]


def test_profile_over_the_limit_is_429(client: TestClient, settings: Settings, devices: list[str]) -> None:
    settings.signing_private_key = TEST_KEY["private_seed"]
    settings.signing_key_id = TEST_KEY["key_id"]
    settings.limit_profile_device_per_minute = 1
    laptop, desktop = devices

    def profile(token: str) -> Any:
        return client.get(
            "/v1/profile",
            params={"harness": "claude-code", "repo": "github.com/devleaps/shop"},
            headers=auth(token),
        )

    assert profile(laptop).status_code == 200
    refused = profile(laptop)
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "60"
    assert profile(desktop).status_code == 200


def test_mcp_session_over_the_limit_is_429(
    client: TestClient, settings: Settings, devices: list[str]
) -> None:
    settings.limit_mcp_session_per_minute = 1
    body = {"endpoint": "company-docs", "repo": "github.com/devleaps/shop"}
    statuses = [
        client.post("/v1/mcp/session", json=body, headers=auth(devices[0])).status_code for _ in range(2)
    ]
    assert statuses[0] != 429 and statuses[1] == 429


def test_mcp_tool_calls_count_against_the_tenant_and_ui_calls_do_not(
    client: TestClient, settings: Settings, published: ConfigVersion
) -> None:
    settings.limit_mcp_per_minute = 2
    assert call(client, OWNER, "list_nodes")[0]
    assert call(client, OWNER, "list_repos")[0]
    ok, text = call(client, OWNER, "list_nodes")
    assert not ok and "429: Too many requests: the mcp limit for your organisation" in text
    # tempa-web's own calls (channel api) are not MCP tool calls.
    assert client.get("/v1/nodes", headers=auth(OWNER)).status_code == 200


# --- routes: the device flow, per client address --------------------------------------------------------


def test_device_code_per_address(client: TestClient, settings: Settings) -> None:
    settings.limit_device_code_ip_per_minute = 2
    assert client.post("/v1/device/code").status_code == 200
    assert client.post("/v1/device/code").status_code == 200
    refused = client.post("/v1/device/code")
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "30"
    assert refused.json()["detail"].startswith("Too many requests: the device_code limit for your network")
    # Behind the ingress every address has its own bucket; what the client writes before it does not count.
    proxied = {"X-Forwarded-For": "203.0.113.7"}
    assert client.post("/v1/device/code", headers=proxied).status_code == 200
    assert client.post("/v1/device/code", headers=proxied).status_code == 200
    spoofed = {"X-Forwarded-For": "6.6.6.6, 203.0.113.7"}
    assert client.post("/v1/device/code", headers=spoofed).status_code == 429


def test_device_token_polling_too_fast_gets_slow_down(client: TestClient, settings: Settings) -> None:
    settings.limit_device_token_ip_per_minute = 1
    first = client.post("/v1/device/token", data={"grant_type": "nope"})
    assert first.status_code == 400
    refused = client.post("/v1/device/token", data={"grant_type": "nope"})
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "60"
    # RFC 8628's slow_down, which every CLI version answers by polling slower.
    assert refused.json()["error"] == "slow_down"


def test_device_pages_per_address(app: FastAPI, client: TestClient, settings: Settings) -> None:
    app.dependency_overrides[get_code_exchanger] = lambda: object()
    settings.limit_device_page_ip_per_minute = 2
    assert client.get("/device").status_code == 200
    assert client.get("/device/callback", params={"state": "x"}).status_code == 400
    refused = client.get("/device")
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "30"
    assert "Too many sign-in attempts" in refused.text
    assert client.post("/device", data={"user_code": "ABCD-EFGH"}).status_code == 429
