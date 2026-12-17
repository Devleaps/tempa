"""A tenant's login policy (TEMPA-067): allowed logins, session lifetime, device lifetime and MFA at the IdP.

The pure rules first (`services/login_policy.py`), then the settings API with its lock-out guard, then every
entry point: Entra requests, Google, GitHub and e-mail sign-ins (tempa-web and the device page), refreshes of
user and device tokens, switching tenants, invites and domain joins. Providers are the fakes of
tests/test_google_github_login.py.
"""

import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.entra import EntraClaims
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.providers import get_login_providers, github_identity
from tempa_api.config import Settings
from tempa_api.db.models import (
    AuditLog,
    ConfigVersion,
    Device,
    DeviceAuthorization,
    Invitation,
    RefreshToken,
    Tenant,
    User,
)
from tempa_api.mail import get_mail_transport
from tempa_api.routes.device import DEVICE_GRANT, get_code_exchanger
from tempa_api.services.login_policy import LoginPolicy, lockout, mfa_in_amr, mfa_proven_entra, refusal
from tests.auth_helpers import (
    ACME_ENTRA_TENANT,
    ENTRA_TENANT,
    DirectoriesVerifier,
    auth,
    confirmed,
    entra_token,
    verifier,
)
from tests.conftest import publish_config
from tests.test_device_auth import FakeEntra
from tests.test_email_login import Recorder, ask, click, configure, mailed
from tests.test_google_github_login import (
    DOMAIN,
    SECRET,
    WEB,
    FakeProvider,
    WebLogin,
    device_code,
    device_sign_in,
    github_login,
    google_login,
    invite,
    member,
    to_web,
    verified_domain,
    web_error,
    web_sign_in,
)
from tests.test_login_providers import NONCE, google, google_id_token
from tests.test_memberships import OWNER
from tests.test_tenant_isolation import acme_config

MFA = {"amr": ["pwd", "mfa"]}


# --- the rules (pure) ---


def test_the_defaults_change_nothing() -> None:
    policy = LoginPolicy()
    assert (policy.allowed_providers, policy.session_hours, policy.device_days, policy.require_mfa) == (
        None,
        12,
        None,
        False,
    )
    for provider in ("entra", "google", "github", "email", None):
        assert refusal(policy, provider, mfa=False) is None


@pytest.mark.parametrize(
    "value",
    [
        {"session_hours": 0},
        {"session_hours": 25},
        {"device_days": 0},
        {"device_days": 91},
        {"allowed_providers": []},
        {"allowed_providers": ["okta"]},
        {"require_mfa": "yes"},
        {"something_else": True},
    ],
)
def test_the_policy_is_typed_and_bounded(value: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LoginPolicy.model_validate(value)


def test_providers_are_kept_once_in_one_order() -> None:
    policy = LoginPolicy.model_validate({"allowed_providers": ["email", "entra", "email"]})
    assert policy.allowed_providers == ["entra", "email"]


@pytest.mark.parametrize("provider", ["entra", "google", "github", "email"])
def test_each_provider_is_allowed_or_refused(provider: str) -> None:
    only_it = LoginPolicy.model_validate({"allowed_providers": [provider]})
    assert refusal(only_it, provider, mfa=False) is None
    others = [p for p in ("entra", "google", "github", "email") if p != provider]
    without_it = LoginPolicy.model_validate({"allowed_providers": others})
    refused = refusal(without_it, provider, mfa=False)
    assert refused is not None and refused.reason == "provider_not_allowed"
    assert "does not allow signing in with" in refused.message


def test_a_device_from_before_login_policies_counts_as_allowed_but_without_mfa() -> None:
    assert refusal(LoginPolicy.model_validate({"allowed_providers": ["google"]}), None, mfa=False) is None
    refused = refusal(LoginPolicy(require_mfa=True), None, mfa=False)
    assert refused is not None and refused.reason == "mfa_required"


@pytest.mark.parametrize(
    ("provider", "mfa", "outcome"),
    [
        ("entra", True, None),
        ("entra", False, "did not prove multi-factor authentication"),
        ("google", True, None),
        ("google", False, "did not prove multi-factor authentication"),
        ("github", False, "cannot prove it"),
        ("github", True, None),  # never happens: GitHub logins never carry mfa
        ("email", False, "cannot prove it"),
    ],
)
def test_which_providers_can_prove_mfa(provider: str, mfa: bool, outcome: str | None) -> None:
    refused = refusal(LoginPolicy(require_mfa=True), provider, mfa)
    if outcome is None:
        assert refused is None
    else:
        assert refused is not None and refused.reason == "mfa_required" and outcome in refused.message
        assert "requires multi-factor authentication" in refused.message


def test_the_mfa_refusal_names_the_logins_that_can_prove_it() -> None:
    policy = LoginPolicy.model_validate({"allowed_providers": ["entra", "github"], "require_mfa": True})
    refused = refusal(policy, "github", mfa=False)
    assert refused is not None and refused.message.endswith("Sign in with Microsoft.")


@pytest.mark.parametrize(
    ("policy", "provider", "mfa", "home", "locked"),
    [
        ({"allowed_providers": ["google"]}, "entra", False, False, "You are signed in with Microsoft"),
        ({"allowed_providers": ["entra"]}, "entra", False, False, None),
        ({"require_mfa": True}, "entra", False, False, "did not prove multi-factor"),
        ({"require_mfa": True}, "entra", True, False, None),
        ({"require_mfa": True}, "github", False, False, "Microsoft or Google"),
        ({"require_mfa": True}, None, False, False, "from before login policies"),
        (
            {"allowed_providers": ["google"]},
            "google",
            False,
            True,
            "home tenant must keep allowing Microsoft",
        ),
        ({"allowed_providers": ["entra", "google"]}, "google", False, True, None),
    ],
)
def test_the_lockout_guard(
    policy: dict[str, Any], provider: str | None, mfa: bool, home: bool, locked: str | None
) -> None:
    reason = lockout(LoginPolicy.model_validate(policy), provider, mfa, home=home)
    if locked is None:
        assert reason is None
    else:
        assert reason is not None and locked in reason


def test_entra_proves_mfa_with_amr_or_a_trusted_authentication_context() -> None:
    assert mfa_proven_entra({"pwd", "mfa"}, set(), [])
    assert not mfa_proven_entra({"pwd"}, set(), [])
    assert mfa_proven_entra({"pwd"}, {"c1"}, ["c1"])
    assert not mfa_proven_entra({"pwd"}, {"c2"}, ["c1"])
    claims = verifier().verify(entra_token("ann@example.com", extra={"amr": ["pwd", "mfa"], "acrs": ["c1"]}))
    assert (claims.auth_methods, claims.auth_contexts) == (frozenset({"pwd", "mfa"}), frozenset({"c1"}))
    plain = verifier().verify(entra_token("ann@example.com"))
    assert (plain.auth_methods, plain.auth_contexts) == (frozenset(), frozenset())


def test_google_proves_mfa_only_with_amr() -> None:
    assert google().identity(google_id_token(amr=["pwd", "mfa"]), NONCE).mfa
    assert not google().identity(google_id_token(amr=["pwd"]), NONCE).mfa
    assert not google().identity(google_id_token(), NONCE).mfa
    assert not mfa_in_amr("mfa")  # not a list


def test_github_never_proves_mfa() -> None:
    identity = github_identity({"id": 1, "login": "ann"}, [{"email": "a@b.example", "primary": True}])
    assert identity.mfa is False


# --- fixtures ---


def set_policy(db: Session, tenant: str, policy: dict[str, Any] | None) -> None:
    """Store a policy as an operator would see it (straight in the database, without the lock-out guard)."""
    row = db.get(Tenant, tenant)
    assert row is not None
    db.refresh(row)
    stored = dict(row.platform_settings or {})
    if policy is None:
        stored.pop("login_policy", None)
    else:
        stored["login_policy"] = LoginPolicy.model_validate(policy).model_dump(mode="json")
    row.platform_settings = stored
    db.commit()


@dataclass
class Providers:
    google: FakeProvider
    github: FakeProvider


@pytest.fixture
def providers(app: FastAPI, settings: Settings) -> Providers:
    settings.token_secret = SECRET
    settings.web_url = WEB
    fakes = Providers(FakeProvider("google", "Google", google_login()), FakeProvider("github", "GitHub"))
    app.dependency_overrides[get_login_providers] = lambda: {"google": fakes.google, "github": fakes.github}
    return fakes


@pytest.fixture
def https(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="https://tempa.test") as c:
        yield c


@pytest.fixture
def acme(app: FastAPI, db: Session, published: ConfigVersion, tmp_path: Path) -> None:
    """devleaps (home) and acme (its own Entra directory), both with a live config."""
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    db.add(Tenant(id="acme", name="Acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")


def acme_owner(extra: dict[str, Any] | None = None) -> dict[str, str]:
    return auth(
        entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT, extra=extra)
    )


def users(db: Session, tenant: str) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).select_from(User).where(User.tenant_id == tenant)) or 0)


# --- the settings API ---

POLICY = {
    "allowed_providers": ["google", "entra"],
    "session_hours": 8,
    "device_days": 30,
    "require_mfa": True,
}


def test_the_platform_owner_sets_the_policy_and_it_is_audited(
    https: TestClient, acme: None, db: Session
) -> None:
    unset = https.get("/v1/tenant/settings", headers=acme_owner()).json()
    assert unset["sources"]["login_policy"] == "default" and "login_policy" in unset["editable"]
    assert unset["platform"]["login_policy"] == {
        "allowed_providers": None,
        "session_hours": 12,
        "device_days": None,
        "require_mfa": False,
    }
    response = https.patch("/v1/tenant/settings", json={"login_policy": POLICY}, headers=acme_owner(MFA))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sources"]["login_policy"] == "tenant"
    assert body["platform"]["login_policy"] == POLICY | {"allowed_providers": ["entra", "google"]}
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "tenant.settings_change"))
    assert entry is not None and entry.tenant_id == "acme"
    assert entry.details["set"] == ["login_policy"]
    assert entry.details["login_policy"]["changed"] == [
        "allowed_providers",
        "device_days",
        "require_mfa",
        "session_hours",
    ]
    assert entry.details["login_policy"]["now"]["require_mfa"] is True

    cleared = https.patch("/v1/tenant/settings", json={"login_policy": None}, headers=acme_owner(MFA)).json()
    assert cleared["sources"]["login_policy"] == "default"


@pytest.mark.parametrize(
    "policy",
    [
        {"session_hours": 48},
        {"device_days": 365},
        {"allowed_providers": []},
        {"allowed_providers": ["saml"]},
        {"require_mfa": "true"},
        {"mfa": True},
    ],
)
def test_a_bad_policy_is_refused(https: TestClient, acme: None, policy: dict[str, Any]) -> None:
    response = https.patch("/v1/tenant/settings", json={"login_policy": policy}, headers=acme_owner(MFA))
    assert response.status_code == 422, response.text


@pytest.mark.parametrize(
    ("policy", "token", "message"),
    [
        ({"allowed_providers": ["google"]}, acme_owner(MFA), "You are signed in with Microsoft"),
        ({"require_mfa": True}, acme_owner(), "did not prove multi-factor authentication"),
    ],
)
def test_the_owner_cannot_lock_themselves_out(
    https: TestClient, acme: None, db: Session, policy: dict[str, Any], token: dict[str, str], message: str
) -> None:
    response = https.patch("/v1/tenant/settings", json={"login_policy": policy}, headers=token)
    assert response.status_code == 409 and message in response.json()["detail"]
    db.expire_all()
    acme_row = db.get(Tenant, "acme")
    assert acme_row is not None and "login_policy" not in acme_row.platform_settings
    assert (
        db.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action == "tenant.settings_change")
        )
        == 0
    )


def test_the_home_tenant_keeps_microsoft_for_its_operators(https: TestClient, acme: None) -> None:
    response = https.patch(
        "/v1/tenant/settings", json={"login_policy": {"allowed_providers": ["google"]}}, headers=auth(OWNER)
    )
    assert response.status_code == 409 and "operators sign in with it" in response.json()["detail"]
    ok = https.patch(
        "/v1/tenant/settings", json={"login_policy": {"allowed_providers": ["entra"]}}, headers=auth(OWNER)
    )
    assert ok.status_code == 200, ok.text


def test_me_says_how_the_caller_signed_in_and_how_long_a_session_lasts(
    https: TestClient, acme: None, db: Session
) -> None:
    me = https.get("/v1/me", headers=acme_owner(MFA)).json()
    assert me["login"] == {"provider": "entra", "mfa": True} and me["session_hours"] == 12
    set_policy(db, "acme", {"session_hours": 4})
    assert https.get("/v1/me", headers=acme_owner()).json()["session_hours"] == 4


# --- Entra: every request ---


def test_entra_requests_follow_the_policy(
    https: TestClient, acme: None, db: Session, settings: Settings
) -> None:
    assert https.get("/v1/me", headers=acme_owner()).status_code == 200
    set_policy(db, "acme", {"allowed_providers": ["google"]})
    refused = https.get("/v1/me", headers=acme_owner())
    assert refused.status_code == 403
    assert refused.json()["detail"].startswith(
        "This Tempa organisation does not allow signing in with Microsoft"
    )

    set_policy(db, "acme", {"require_mfa": True})
    assert https.get("/v1/me", headers=acme_owner()).status_code == 403
    assert https.get("/v1/me", headers=acme_owner(MFA)).status_code == 200
    context = acme_owner({"amr": ["pwd"], "acrs": ["c1"]})
    assert https.get("/v1/me", headers=context).status_code == 403
    settings.entra_mfa_auth_contexts = ["c1"]
    assert https.get("/v1/me", headers=context).status_code == 200


def test_a_refused_entra_sign_in_creates_nobody(https: TestClient, acme: None, db: Session) -> None:
    set_policy(db, "acme", {"allowed_providers": ["email"]})
    before = users(db, "acme")
    newcomer = auth(entra_token("new@acme.example", [], tenant=ACME_ENTRA_TENANT))
    assert https.post("/v1/auth/login", headers=newcomer).status_code == 403
    assert users(db, "acme") == before


# --- Google, GitHub and e-mail on tempa-web ---


@pytest.mark.parametrize(
    ("provider", "login", "policy", "outcome"),
    [
        ("google", google_login(), {"allowed_providers": ["google"]}, None),
        ("google", google_login(), {"allowed_providers": ["entra", "github"]}, "provider_not_allowed"),
        ("github", github_login(), {"allowed_providers": ["github"]}, None),
        ("github", github_login(), {"allowed_providers": ["entra", "google"]}, "provider_not_allowed"),
        ("google", google_login(), {"require_mfa": True}, "mfa_required"),
        ("github", github_login(), {"require_mfa": True}, "mfa_required"),
    ],
)
def test_web_sign_ins_follow_the_policy(
    https: TestClient,
    providers: Providers,
    acme: None,
    owner_engine: Engine,
    db: Session,
    provider: str,
    login: ProviderIdentity,
    policy: dict[str, Any],
    outcome: str | None,
) -> None:
    getattr(providers, provider).identity = login
    member(owner_engine, login, "acme")
    set_policy(db, "acme", policy)
    if outcome is None:
        assert web_sign_in(https, provider)["tenant"] == "acme"
    else:
        assert web_error(https, provider) == outcome


def test_a_google_sign_in_with_mfa_passes_a_policy_that_requires_it(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    providers.google.identity = ProviderIdentity(
        "google", "g-ann", f"ann@{DOMAIN}", True, name="Ann", hosted_domain=DOMAIN, mfa=True
    )
    member(owner_engine, google_login(), "acme")
    set_policy(db, "acme", {"require_mfa": True})
    tokens = web_sign_in(https)
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    assert claims["mfa"] is True
    assert https.get("/v1/me", headers=auth(tokens["access_token"])).json()["login"] == {
        "provider": "google",
        "mfa": True,
    }


def test_an_email_link_is_no_second_factor(
    https: TestClient, app: FastAPI, settings: Settings, acme: None, owner_engine: Engine, db: Session
) -> None:
    configure(settings)
    outbox = Recorder()
    app.dependency_overrides[get_mail_transport] = lambda: outbox
    address = f"ann@{DOMAIN}"
    member(owner_engine, ProviderIdentity("email", address, address, True), "acme")
    set_policy(db, "acme", {"require_mfa": True})
    web = WebLogin()
    ask(https, address, web=web)
    assert to_web(click(https, mailed(outbox, address)), web)["error"] == "mfa_required"


# --- session lifetime and refreshes ---


def refresh(client: TestClient, token: str) -> Any:
    return client.post("/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": token})


def test_session_hours_end_the_sign_in(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    set_policy(db, "acme", {"session_hours": 2})
    tokens = web_sign_in(https)
    claims = jwt.decode(tokens["refresh_token"], options={"verify_signature": False})
    assert claims["sxp"] - claims["sat"] == 2 * 3600 and claims["exp"] <= claims["sat"] + 2 * 3600
    assert tokens["session_expires_at"] == claims["sxp"]  # tempa-web's session cookie ends then


def test_a_shorter_session_ends_existing_sign_ins_at_the_next_refresh(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    tokens = web_sign_in(https)
    claims = jwt.decode(tokens["refresh_token"], options={"verify_signature": False})
    assert claims["sxp"] - claims["sat"] == 12 * 3600
    set_policy(db, "acme", {"session_hours": 1})
    fresh = refresh(https, tokens["refresh_token"])
    assert fresh.status_code == 200, fresh.text
    renewed = jwt.decode(fresh.json()["refresh_token"], options={"verify_signature": False})
    assert renewed["sxp"] == claims["sat"] + 3600
    # A sign-in that began two hours ago is over under a one-hour policy.
    old = jwt.encode(claims | {"sat": int(time.time()) - 7200}, SECRET, algorithm="HS256")
    ended = refresh(https, old)
    assert ended.status_code == 401 and ended.json()["error"] == "invalid_grant"


def test_a_disallowed_provider_stops_at_the_next_refresh_and_request(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    tokens = web_sign_in(https)
    set_policy(db, "acme", {"allowed_providers": ["entra"]})
    refused = refresh(https, tokens["refresh_token"])
    assert refused.status_code == 401 and refused.json()["error"] == "invalid_grant"
    assert "does not allow signing in with Google" in refused.json()["error_description"]
    me = https.get("/v1/me", headers=auth(tokens["access_token"]))
    assert me.status_code == 403 and "does not allow signing in with Google" in me.json()["detail"]


def test_switching_into_a_tenant_follows_that_tenants_policy(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    tokens = web_sign_in(https, tenant="acme")
    headers = auth(tokens["access_token"]) | {"X-Tempa-Tenant": "devleaps"}
    assert https.get("/v1/me", headers=headers).status_code == 200
    set_policy(db, "devleaps", {"allowed_providers": ["entra"]})
    assert https.get("/v1/me", headers=headers).status_code == 403
    assert (
        https.get("/v1/me", headers=auth(tokens["access_token"])).status_code == 200
    )  # acme still allows it


# --- invites and domain joins ---


def test_an_invite_cannot_bring_a_login_the_tenant_does_not_allow(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    token = invite(https)
    set_policy(db, "devleaps", {"allowed_providers": ["entra"]})
    assert web_error(https, invite=token) == "provider_not_allowed"
    # Accepting with the link from another tenant's sign-in: the invite's tenant refuses the login too.
    member(owner_engine, google_login(), "acme")
    tokens = web_sign_in(https, tenant="acme")
    accepted = https.post(
        "/v1/invitations/accept", json={"token": token}, headers=auth(tokens["access_token"])
    )
    assert accepted.status_code == 403
    db.expire_all()
    assert db.scalar(select(Invitation.status)) == "pending"
    assert users(db, "devleaps") == 1  # the owner who invited, nobody else


def test_a_domain_join_respects_the_policy(
    https: TestClient, providers: Providers, acme: None, db: Session
) -> None:
    verified_domain(db, "acme")
    set_policy(db, "acme", {"allowed_providers": ["entra", "email"]})
    assert web_error(https) == "provider_not_allowed"
    assert users(db, "acme") == 0


# --- the device page and CLI devices ---


@dataclass
class MfaEntra(FakeEntra):
    """The device page's Entra, with the `amr` its ID token carries."""

    amr: frozenset[str] = frozenset()

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> EntraClaims:
        claims = super().exchange(
            code=code, redirect_uri=redirect_uri, code_verifier=code_verifier, nonce=nonce
        )
        return EntraClaims(**{**claims.__dict__, "auth_methods": self.amr})


@pytest.fixture
def entra(app: FastAPI, settings: Settings) -> MfaEntra:
    settings.token_secret = SECRET
    fake = MfaEntra()
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return fake


def entra_device_page(client: TestClient, entra: MfaEntra, user_code: str) -> Any:
    client.post("/device", data={"user_code": user_code}, follow_redirects=False)
    signed_in = client.get("/device/callback", params={"state": entra.seen[-1]["state"], "code": "the-code"})
    return confirmed(client, signed_in)  # TEMPA-211


def poll(client: TestClient, device_code: str, **extra: str) -> Any:
    return client.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": device_code} | extra
    )


def device_of(db: Session, tokens: dict[str, Any]) -> Device:
    db.expire_all()
    device = db.get(Device, uuid.UUID(tokens["device_id"]))
    assert device is not None
    return device


def test_an_entra_device_login_needs_mfa_where_required_and_records_it(
    https: TestClient, entra: MfaEntra, published: ConfigVersion, db: Session
) -> None:
    set_policy(db, "devleaps", {"require_mfa": True})
    code = device_code(https)
    page = entra_device_page(https, entra, code["user_code"])
    assert page.status_code == 403 and "requires multi-factor authentication" in page.text
    db.expire_all()
    assert db.scalar(select(DeviceAuthorization.status)) == "pending"  # another login may still approve it

    entra.amr = frozenset({"pwd", "mfa"})
    assert entra_device_page(https, entra, code["user_code"]).status_code == 200
    tokens = poll(https, code["device_code"]).json()
    device = device_of(db, tokens)
    assert (device.login_provider, device.login_mfa) == ("entra", True)
    assert https.get("/v1/me", headers=auth(tokens["access_token"])).json()["login"] == {
        "provider": "entra",
        "mfa": True,
    }


def entra_device(client: TestClient, entra: MfaEntra) -> dict[str, Any]:
    code = device_code(client)
    assert entra_device_page(client, entra, code["user_code"]).status_code == 200
    tokens: dict[str, Any] = poll(client, code["device_code"]).json()
    assert "refresh_token" in tokens, tokens
    return tokens


def device_refresh(client: TestClient, token: str) -> Any:
    return client.post("/v1/device/token", data={"grant_type": "refresh_token", "refresh_token": token})


def test_a_device_refresh_follows_the_policy_as_it_is_now(
    https: TestClient, entra: MfaEntra, published: ConfigVersion, db: Session
) -> None:
    tokens = entra_device(https, entra)
    set_policy(db, "devleaps", {"allowed_providers": ["entra", "google"]})
    fresh = device_refresh(https, tokens["refresh_token"])
    assert fresh.status_code == 200, fresh.text
    set_policy(db, "devleaps", {"require_mfa": True})
    refused = device_refresh(https, fresh.json()["refresh_token"])
    assert refused.status_code == 401 and refused.json()["error"] == "invalid_grant"
    assert "requires multi-factor authentication" in refused.json()["error_description"]
    assert "tempa login" in refused.json()["error_description"]


def test_device_days_cap_a_device_login(
    https: TestClient, entra: MfaEntra, published: ConfigVersion, db: Session
) -> None:
    set_policy(db, "devleaps", {"device_days": 7})
    tokens = entra_device(https, entra)
    device = device_of(db, tokens)
    expires = db.scalar(select(RefreshToken.expires_at).where(RefreshToken.device_id == device.id))
    assert expires is not None and expires <= device.created_at + timedelta(days=7, seconds=5)
    db.execute(
        update(Device).where(Device.id == device.id).values(created_at=datetime.now(UTC) - timedelta(days=8))
    )
    db.commit()
    refused = device_refresh(https, tokens["refresh_token"])
    assert refused.status_code == 401 and "every 7 days" in refused.json()["error_description"]


def test_without_device_days_devices_keep_their_refresh_token_lifetime(
    https: TestClient, entra: MfaEntra, published: ConfigVersion, db: Session, settings: Settings
) -> None:
    tokens = entra_device(https, entra)
    device = device_of(db, tokens)
    expires = db.scalar(select(RefreshToken.expires_at).where(RefreshToken.device_id == device.id))
    assert expires is not None
    assert expires >= datetime.now(UTC) + timedelta(days=settings.refresh_token_ttl_days - 1)


def test_a_device_from_before_login_policies(
    https: TestClient, entra: MfaEntra, published: ConfigVersion, db: Session
) -> None:
    tokens = entra_device(https, entra)
    db.execute(update(Device).values(login_provider=None, login_mfa=None))
    db.commit()
    set_policy(db, "devleaps", {"allowed_providers": ["google"]})
    fresh = device_refresh(https, tokens["refresh_token"])
    assert fresh.status_code == 200, fresh.text  # its provider is unknown: allowed
    set_policy(db, "devleaps", {"require_mfa": True})
    assert device_refresh(https, fresh.json()["refresh_token"]).status_code == 401  # MFA not proven


def test_a_google_device_records_its_login_and_github_is_refused_on_the_page(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    code = device_code(https)
    assert device_sign_in(https, code["user_code"], "google").status_code == 200
    device = device_of(db, poll(https, code["device_code"]).json())
    assert (device.login_provider, device.login_mfa) == ("google", False)

    providers.github.identity = github_login("gh-ann@example.com")  # its own account (no linking, TEMPA-212)
    member(owner_engine, github_login("gh-ann@example.com"), "acme")
    set_policy(db, "acme", {"allowed_providers": ["google"]})
    second = device_code(https)
    page = device_sign_in(https, second["user_code"], "github")
    assert page.status_code == 403 and "does not allow signing in with GitHub" in page.text
    db.expire_all()
    pending = db.scalar(
        select(DeviceAuthorization.status).where(DeviceAuthorization.user_code == second["user_code"])
    )
    assert pending == "pending"


def test_the_confirmed_tenants_policy_applies_when_the_cli_polls(
    https: TestClient, providers: Providers, acme: None, owner_engine: Engine, db: Session
) -> None:
    member(owner_engine, google_login(), "acme")
    member(owner_engine, google_login(), "devleaps")
    code = device_code(https)
    assert "Choose an organisation" in device_sign_in(https, code["user_code"], "google").text
    assert confirmed(https, https.post("/v1/auth/choose", data={"tenant": "acme"})).status_code == 200
    set_policy(db, "acme", {"allowed_providers": ["entra"]})  # between the confirmation and the poll
    refused = poll(https, code["device_code"], tenant="acme")
    assert refused.json()["error"] == "access_denied"
    assert "does not allow signing in with Google" in refused.json()["error_description"]
    assert poll(https, code["device_code"]).json()["error"] == "access_denied"  # the code is spent
