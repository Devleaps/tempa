"""Invites say who invites you to what before you accept, and check the invited address (TEMPA-222).

Before, the token alone was the proof: anyone signed in with any address who held the link got the role, and
nothing showed the organisation, the inviter or the role first. A link into an attacker's tenant (whose config
then reaches the laptop) looked like any other invite.
"""

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import Invitation
from tests.auth_helpers import entra_token
from tests.test_memberships import NL_ADMIN, OWNER, TARGET, accept, invite, roles_of, token_of
from tests.test_memberships import people as people  # noqa: F401 (fixture)


def preview(client: TestClient, token: str) -> Any:
    return client.post("/v1/invitations/preview", json={"token": token})


def test_the_preview_shows_organisation_inviter_role_address_and_expiry(
    client: TestClient, people: dict[str, uuid.UUID]
) -> None:
    token = token_of(invite(client, NL_ADMIN, "team-data", "team_lead", email="new@example.com"))
    shown = preview(client, token)  # no sign-in needed: the token is the proof of the invite
    assert shown.status_code == 200, shown.text
    body = shown.json()["invitation"]
    assert {k: body[k] for k in ("tenant", "inviter", "role", "role_label", "node", "email")} == {
        "tenant": "devleaps",
        "inviter": "nl@example.com",
        "role": "team_lead",
        "role_label": "Team lead",
        "node": "team-data",
        "email": "new@example.com",
    }
    assert body["organisation"] and body["expires_at"]


def test_the_preview_of_an_unknown_or_spent_invite(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    assert preview(client, "tinv_" + "x" * 43).status_code == 404
    token = token_of(invite(client, OWNER, "team-data", "developer", email=TARGET))
    assert accept(client, entra_token(TARGET), token).status_code == 200
    assert preview(client, token).status_code == 410


def test_another_address_needs_a_confirmation_for_a_developer_invite(
    client: TestClient, people: dict[str, uuid.UUID]
) -> None:
    token = token_of(invite(client, OWNER, "team-data", "developer", email="new@example.com"))
    someone = entra_token("someone.else@example.com")
    refused = accept(client, someone, token)
    assert refused.status_code == 409 and "Confirm" in refused.json()["detail"]
    assert ("team-data", "developer") not in roles_of(client, someone)
    accepted = accept(client, someone, token, confirm=True)
    assert accepted.status_code == 200 and accepted.json()["address_matched"] is False
    assert ("team-data", "developer") in roles_of(client, someone)


def test_another_address_never_accepts_a_role_above_developer(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    token = token_of(invite(client, OWNER, "team-data", "node_admin", email="new@example.com"))
    someone = entra_token("someone.else@example.com")
    refused = accept(client, someone, token, confirm=True)
    assert refused.status_code == 403
    assert "ask owner@example.com to invite someone.else@example.com" in refused.json()["detail"]
    db.expire_all()
    assert db.scalar(select(Invitation.status)) == "pending"  # still there for the invited address


def test_the_invited_address_accepts_at_once(client: TestClient, people: dict[str, uuid.UUID]) -> None:
    token = token_of(invite(client, OWNER, "team-data", "node_admin", email=TARGET))
    accepted = accept(client, entra_token(TARGET), token)
    assert accepted.status_code == 200 and accepted.json()["address_matched"] is True
    assert accepted.json()["organisation"]
