"""Tempa sign-ins can be revoked (TEMPA-229): signing out ends the session server-side, refresh tokens rotate
with reuse detection, and a login code works once on every replica.

Before, the Google, GitHub and e-mail sign-ins were stateless: signing out deleted tempa-web's cookies, but a
copied refresh token kept working for the rest of the sign-in (12 hours), refreshes never rotated, and a spent
login code was only remembered in one process's memory.
"""

import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.providers import get_login_providers
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import UserSession
from tempa_api.main import create_app
from tests import auth_helpers
from tests.auth_helpers import auth
from tests.test_google_github_login import (
    SECRET,
    Providers,
    back_from_provider,
    google_login,
    member,
    redeem,
    to_web,
    web_sign_in,
    web_start,
)
from tests.test_google_github_login import acme as acme  # noqa: F401 (fixture)
from tests.test_google_github_login import https as https  # noqa: F401 (fixture)
from tests.test_google_github_login import providers as providers  # noqa: F401 (fixture)


def refresh(client: TestClient, token: str) -> Any:
    return client.post("/v1/auth/token", data={"grant_type": "refresh_token", "refresh_token": token})


def signed_in(https: TestClient, owner_engine: Any) -> dict[str, Any]:
    member(owner_engine, google_login(), "acme")
    return web_sign_in(https)


def after_grace(db: Session) -> None:
    """The session's last rotation was a minute ago: past the grace window for its previous refresh token."""
    db.execute(update(UserSession).values(rotated_at=datetime.now(UTC) - timedelta(minutes=1)))
    db.commit()


def jti(token: str) -> Any:
    return jwt.decode(token, options={"verify_signature": False})["jti"]


def test_signing_out_ends_the_session_for_access_and_refresh_tokens(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, db: Session
) -> None:
    tokens = signed_in(https, owner_engine)
    assert jwt.decode(tokens["access_token"], options={"verify_signature": False})["sid"]
    assert https.get("/v1/me", headers=auth(tokens["access_token"])).status_code == 200
    out = https.post("/v1/auth/logout", headers=auth(tokens["access_token"]))
    assert out.status_code == 200 and out.json() == {"revoked": True}
    me = https.get("/v1/me", headers=auth(tokens["access_token"]))
    assert me.status_code == 401 and "signed out" in me.json()["detail"]
    assert refresh(https, tokens["refresh_token"]).status_code == 401
    # Signing out again changes nothing; without a Tempa token there is nothing to sign out.
    assert https.post("/v1/auth/logout", headers=auth(tokens["refresh_token"])).json() == {"revoked": False}
    assert https.post("/v1/auth/logout").status_code == 401


def test_a_refresh_rotates_and_a_reused_refresh_token_ends_the_session(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, db: Session
) -> None:
    first = signed_in(https, owner_engine)
    second = refresh(https, first["refresh_token"])
    assert second.status_code == 200, second.text
    rotated = second.json()
    assert rotated["refresh_token"] != first["refresh_token"]
    after_grace(db)
    reused = refresh(https, first["refresh_token"])  # a copy of the old one
    assert reused.status_code == 401 and "already used" in reused.json()["error_description"]
    # The whole session is over: the latest refresh token and the access tokens too.
    assert refresh(https, rotated["refresh_token"]).status_code == 401
    assert https.get("/v1/me", headers=auth(rotated["access_token"])).status_code == 401
    db.expire_all()
    assert db.scalar(select(UserSession.revoked_at)) is not None


def test_the_previous_refresh_token_still_works_just_after_a_rotation(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, db: Session
) -> None:
    """Two requests of one browser tab refresh at once: the second presents the token the first just spent."""
    first = signed_in(https, owner_engine)
    rotated = refresh(https, first["refresh_token"]).json()
    again = refresh(https, first["refresh_token"])
    assert again.status_code == 200, again.text
    # The same refresh token id as the rotation gave: whichever answer the browser keeps, the chain goes on.
    assert jti(again.json()["refresh_token"]) == jti(rotated["refresh_token"])
    assert https.get("/v1/me", headers=auth(again.json()["access_token"])).status_code == 200
    db.expire_all()
    assert db.scalar(select(UserSession.revoked_at)) is None
    assert refresh(https, again.json()["refresh_token"]).status_code == 200


def test_a_refresh_token_two_rotations_old_ends_the_session_inside_the_grace_window(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, db: Session
) -> None:
    first = signed_in(https, owner_engine)
    second = refresh(https, first["refresh_token"]).json()
    third = refresh(https, second["refresh_token"]).json()
    stale = refresh(https, first["refresh_token"])
    assert stale.status_code == 401 and "already used" in stale.json()["error_description"]
    assert refresh(https, third["refresh_token"]).status_code == 401
    db.expire_all()
    assert db.scalar(select(UserSession.revoked_at)) is not None


def test_without_a_grace_window_a_reused_refresh_token_ends_the_session_at_once(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, settings: Settings
) -> None:
    settings.refresh_grace_seconds = 0
    first = signed_in(https, owner_engine)
    rotated = refresh(https, first["refresh_token"]).json()
    assert refresh(https, first["refresh_token"]).status_code == 401
    assert refresh(https, rotated["refresh_token"]).status_code == 401


def test_two_refreshes_at_once_both_get_tokens_and_the_session_lives(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, settings: Settings, db: Session
) -> None:
    first = signed_in(https, owner_engine)
    replicas = [second_replica(settings, providers), second_replica(settings, providers)]
    barrier = threading.Barrier(2)
    answers: list[Any] = []

    def race(client: TestClient) -> None:
        barrier.wait()
        answers.append(refresh(client, first["refresh_token"]))

    threads = [threading.Thread(target=race, args=(c,)) for c in replicas]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert [a.status_code for a in answers] == [200, 200], [a.text for a in answers]
    one, two = (a.json()["refresh_token"] for a in answers)
    assert jti(one) == jti(two)
    db.expire_all()
    assert db.scalar(select(UserSession.revoked_at)) is None
    assert refresh(https, one).status_code == 200


def test_a_refresh_token_from_before_sessions_gets_one(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, settings: Settings
) -> None:
    tokens = signed_in(https, owner_engine)
    claims = jwt.decode(tokens["refresh_token"], options={"verify_signature": False})
    legacy = jwt.encode(
        {k: v for k, v in claims.items() if k not in ("sid", "jti")}, SECRET, algorithm="HS256"
    )
    renewed = refresh(https, legacy)
    assert renewed.status_code == 200, renewed.text
    assert jwt.decode(renewed.json()["access_token"], options={"verify_signature": False})["sid"]


def second_replica(settings: Settings, providers: Providers) -> TestClient:
    """Another tempa-api process against the same database (its own memory)."""
    app: FastAPI = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    app.dependency_overrides[get_login_providers] = lambda: {
        "google": providers.google,
        "github": providers.github,
    }
    return TestClient(app, base_url="https://tempa.test")


def test_a_login_code_spent_on_one_replica_is_refused_on_another(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, settings: Settings
) -> None:
    member(owner_engine, google_login(), "acme")
    web, state = web_start(https, "google")
    query = to_web(back_from_provider(https, "google", state), web)
    assert redeem(https, query["code"], web.verifier).status_code == 200
    other = second_replica(settings, providers)
    replay = redeem(other, query["code"], web.verifier)
    assert replay.status_code == 400 and "already used" in replay.json()["error_description"]


def test_finished_sessions_are_cleaned_up(
    https: TestClient, providers: Providers, acme: None, owner_engine: Any, db: Session
) -> None:
    signed_in(https, owner_engine)
    db.execute(update(UserSession).values(expires_at=datetime(2020, 1, 1, tzinfo=UTC)))
    db.commit()
    signed_in(https, owner_engine)  # the next sign-in removes sessions that ended more than a day ago
    db.expire_all()
    assert len(db.scalars(select(UserSession)).all()) == 1
