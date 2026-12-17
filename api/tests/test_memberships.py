"""Memberships managed in Tempa (TEMPA-064): manual roles next to config roles, the permission rules, invites,
outgoing mail and tenant isolation.

The fixture tree: devleaps (tenant) → opco-nl → dept-delivery → team-platform, opco-nl → team-data, and
opco-sr. Config roles come from the Entra groups in the fixture config (grp-platform-owners: platform_owner on
the tenant, grp-nl-admins: node_admin on opco-nl, grp-platform-leads: team_lead on team-platform,
grp-platform: developer on team-platform with default, grp-auditors: auditor on the tenant).
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.principal import ROLE_PERMISSIONS, Binding, Principal
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Identity, Invitation, Member, Node, Tenant
from tempa_api.db.rls import bind_tenant
from tempa_api.mail import MailError, OutgoingMail, get_mail_transport
from tempa_api.services.accounts import sign_in
from tempa_api.services.memberships import hash_token
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, DirectoriesVerifier, auth, entra_token
from tests.conftest import publish_config
from tests.test_mcp_server import call as mcp
from tests.test_tenant_isolation import acme_config

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
DEV = entra_token("dev@example.com", ["grp-platform"])
TOKENS = {"owner": OWNER, "nl_admin": NL_ADMIN, "lead": LEAD, "auditor": AUDITOR, "dev": DEV}
TARGET = "target@example.com"
"""Someone who signed in once and has no config role: the person roles are granted to."""


def me(client: TestClient, token: str) -> dict[str, Any]:
    response = client.get("/v1/me", headers=auth(token))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def roles_of(client: TestClient, token: str) -> set[tuple[str, str]]:
    return {(r["node"], r["role"]) for r in me(client, token)["roles"]}


def actions(db: Session, prefix: str = "member.") -> list[AuditLog]:
    db.expire_all()
    return [r for r in db.scalars(select(AuditLog).order_by(AuditLog.id)) if r.action.startswith(prefix)]


@pytest.fixture
def people(client: TestClient, published: ConfigVersion) -> dict[str, uuid.UUID]:
    """Everyone has signed in once (so they have a user in the tenant)."""
    ids = {name: uuid.UUID(me(client, token)["user_id"]) for name, token in TOKENS.items()}
    ids["target"] = uuid.UUID(me(client, entra_token(TARGET))["user_id"])
    return ids


def grant(client: TestClient, token: str, node: str, role: str, email: str = TARGET) -> Any:
    return client.post(f"/v1/nodes/{node}/members", json={"email": email, "role": role}, headers=auth(token))


def invite(client: TestClient, token: str, node: str, role: str, email: str = "new@example.com") -> Any:
    return client.post(
        f"/v1/nodes/{node}/invitations", json={"email": email, "role": role}, headers=auth(token)
    )


def accept(client: TestClient, token: str, invite_token: str, *, confirm: bool = False) -> Any:
    """Accept with the token; `confirm`: the person confirms an invite sent to another address (TEMPA-222)."""
    body = {"token": invite_token, "confirm_mismatch": confirm}
    return client.post("/v1/invitations/accept", json=body, headers=auth(token))


def token_of(response: Any) -> str:
    url = response.json()["accept_url"]
    assert url.startswith("http://127.0.0.1:3100/invite/tinv_"), url
    return str(url.rsplit("/", 1)[1])


# --- the rule, without a database -------------------------------------------------------------------------


def principal(*bindings: tuple[tuple[str, ...], str]) -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        tenant_id="devleaps",
        email="x@example.com",
        bindings=tuple(Binding(path=p, role=r) for p, r in bindings),
    )


ROOT = ("devleaps",)
NL = ("devleaps", "opco-nl")
TEAM = ("devleaps", "opco-nl", "dept-delivery", "team-platform")
SR = ("devleaps", "opco-sr")
ADMIN_CANNOT = {"platform_owner", "partner_admin", "standards_owner"}
"""What a node admin may not hand out: roles with a permission they lack (a standards owner writes content in
drafts, `config.edit_content`, TEMPA-280)."""


@pytest.mark.parametrize(
    ("bindings", "path", "allowed"),
    [
        ([(ROOT, "platform_owner")], ROOT, set(ROLE_PERMISSIONS)),
        ([(ROOT, "platform_owner")], TEAM, set(ROLE_PERMISSIONS)),
        ([(NL, "node_admin")], NL, set(ROLE_PERMISSIONS) - ADMIN_CANNOT),
        ([(NL, "node_admin")], TEAM, set(ROLE_PERMISSIONS) - ADMIN_CANNOT),
        ([(NL, "node_admin")], ROOT, set()),  # above their subtree
        ([(NL, "node_admin")], SR, set()),  # beside it
        ([(TEAM, "team_lead")], TEAM, set()),  # no member.write
        ([(ROOT, "auditor")], TEAM, set()),
        # A node admin of the whole tenant may not make a tenant-wide auditor: that one reads the evidence
        # report (`evidence.read`, TEMPA-288), which the node admin cannot. Below the tenant node, where
        # `evidence.read` does nothing, they may.
        ([(ROOT, "node_admin")], ROOT, set(ROLE_PERMISSIONS) - ADMIN_CANNOT - {"auditor"}),
        ([(ROOT, "node_admin")], NL, set(ROLE_PERMISSIONS) - ADMIN_CANNOT),
        ([(TEAM, "developer")], TEAM, set()),
        # A node admin on the team who is also auditor on the tenant may hand out auditor there.
        (
            [(TEAM, "node_admin"), (ROOT, "auditor")],
            TEAM,
            set(ROLE_PERMISSIONS) - ADMIN_CANNOT,
        ),
    ],
)
def test_who_may_assign_which_role_where(
    bindings: list[tuple[tuple[str, ...], str]], path: tuple[str, ...], allowed: set[str]
) -> None:
    p = principal(*bindings)
    assert {role for role in ROLE_PERMISSIONS if p.may_assign(role, path)} == allowed
    assert p.assignable_roles(path) == [r for r in ROLE_PERMISSIONS if r in allowed]


def test_node_admins_and_owners_may_write_members_leads_and_auditors_read() -> None:
    writers = {r for r, perms in ROLE_PERMISSIONS.items() if "member.write" in perms}
    readers = {r for r, perms in ROLE_PERMISSIONS.items() if "member.read" in perms}
    assert writers == {"platform_owner", "node_admin"}
    assert readers == {"platform_owner", "node_admin", "team_lead", "auditor"}


# --- the permission matrix through the API ----------------------------------------------------------------

MATRIX = [
    # who, node, role, may
    ("owner", "devleaps", "platform_owner", True),
    ("owner", "team-data", "node_admin", True),
    ("owner", "opco-sr", "developer", True),
    ("nl_admin", "opco-nl", "node_admin", True),
    ("nl_admin", "team-platform", "developer", True),
    ("nl_admin", "team-data", "auditor", True),
    ("nl_admin", "team-platform", "platform_owner", False),
    ("nl_admin", "devleaps", "developer", False),
    ("nl_admin", "opco-sr", "developer", False),
    ("lead", "team-platform", "developer", False),
    ("auditor", "team-data", "developer", False),
    ("dev", "team-platform", "developer", False),
]


@pytest.mark.parametrize(("who", "node", "role", "may"), MATRIX)
def test_grant_matrix(
    client: TestClient, people: dict[str, uuid.UUID], who: str, node: str, role: str, may: bool
) -> None:
    response = grant(client, TOKENS[who], node, role)
    assert response.status_code == (200 if may else 403), response.text
    assert ((node, role) in roles_of(client, entra_token(TARGET))) is may


@pytest.mark.parametrize(("who", "node", "role", "may"), MATRIX)
def test_revoke_matrix(
    client: TestClient, people: dict[str, uuid.UUID], who: str, node: str, role: str, may: bool
) -> None:
    assert grant(client, OWNER, node, role).status_code == 200
    response = client.delete(
        f"/v1/nodes/{node}/members/{people['target']}/roles/{role}", headers=auth(TOKENS[who])
    )
    assert response.status_code == (200 if may else 403), response.text
    assert ((node, role) in roles_of(client, entra_token(TARGET))) is not may


@pytest.mark.parametrize(("who", "node", "role", "may"), MATRIX)
def test_invite_matrix(
    client: TestClient, people: dict[str, uuid.UUID], who: str, node: str, role: str, may: bool
) -> None:
    response = invite(client, TOKENS[who], node, role)
    assert response.status_code == (201 if may else 403), response.text


@pytest.mark.parametrize(
    ("who", "node", "status"),
    [
        ("owner", "opco-sr", 200),
        ("nl_admin", "team-data", 200),
        ("nl_admin", "opco-sr", 403),
        ("lead", "team-platform", 200),
        ("lead", "team-data", 403),
        ("auditor", "team-platform", 200),
        ("dev", "team-platform", 403),
    ],
)
def test_who_may_list_members(
    client: TestClient, people: dict[str, uuid.UUID], who: str, node: str, status: int
) -> None:
    assert client.get(f"/v1/nodes/{node}/members", headers=auth(TOKENS[who])).status_code == status


def test_the_answer_says_why_it_is_refused(client: TestClient, people: dict[str, uuid.UUID]) -> None:
    assert grant(client, NL_ADMIN, "opco-sr", "developer").json()["detail"] == "outside your part of the tree"
    detail = grant(client, NL_ADMIN, "team-platform", "platform_owner").json()["detail"]
    assert "platform_owner" in detail and "more than your own roles" in detail
    assert client.get("/v1/nodes/nope/members", headers=auth(OWNER)).status_code == 404


# --- members, config and manual ---------------------------------------------------------------------------


def test_members_list_each_role_with_its_source(client: TestClient, people: dict[str, uuid.UUID]) -> None:
    assert grant(client, OWNER, "team-platform", "developer", email="lead@example.com").status_code == 200
    body = client.get("/v1/nodes/team-platform/members", headers=auth(NL_ADMIN)).json()
    assert body["node"] == "team-platform"
    assert body["path"] == "devleaps.opco-nl.dept-delivery.team-platform"
    by_email = {m["email"]: m["roles"] for m in body["members"]}
    assert by_email == {
        "dev@example.com": [{"role": "developer", "source": "config"}],
        "lead@example.com": [
            {"role": "team_lead", "source": "config"},
            {"role": "developer", "source": "manual"},
        ],
    }
    assert body["assignable_roles"] == [r for r in ROLE_PERMISSIONS if r not in ADMIN_CANNOT]
    assert body["invitations"] == []


def test_granting_is_idempotent_and_audited_once(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    first = grant(client, NL_ADMIN, "team-data", "developer")
    again = grant(client, NL_ADMIN, "team-data", "developer")
    assert (first.json()["changed"], again.json()["changed"]) == (True, False)
    assert first.json()["member"]["roles"] == [{"role": "developer", "source": "manual"}]
    [entry] = actions(db)
    assert (entry.action, entry.actor, entry.target) == ("member.grant", "nl@example.com", TARGET)
    assert entry.node_path == "devleaps.opco_nl.team_data"
    assert entry.details == {"role": "developer", "source": "manual", "node": "devleaps.opco-nl.team-data"}


def test_granting_by_user_id_and_to_unknown_people(client: TestClient, people: dict[str, uuid.UUID]) -> None:
    by_id = client.post(
        "/v1/nodes/team-data/members",
        json={"user_id": str(people["target"]), "role": "auditor"},
        headers=auth(OWNER),
    )
    assert by_id.status_code == 200
    unknown = grant(client, OWNER, "team-data", "developer", email="nobody@example.com")
    assert unknown.status_code == 404 and "invite them instead" in unknown.json()["detail"]
    assert grant(client, OWNER, "team-data", "wizard").status_code == 422


def test_a_config_role_cannot_be_revoked_here(client: TestClient, people: dict[str, uuid.UUID]) -> None:
    response = client.delete(
        f"/v1/nodes/team-platform/members/{people['lead']}/roles/team_lead", headers=auth(OWNER)
    )
    assert response.status_code == 409
    assert "config repo" in response.json()["detail"]
    missing = client.delete(
        f"/v1/nodes/team-data/members/{people['lead']}/roles/developer", headers=auth(OWNER)
    )
    assert missing.status_code == 404


def test_revoking_is_audited(client: TestClient, people: dict[str, uuid.UUID], db: Session) -> None:
    grant(client, OWNER, "team-data", "developer")
    response = client.delete(
        f"/v1/nodes/team-data/members/{people['target']}/roles/developer", headers=auth(NL_ADMIN)
    )
    assert response.json()["member"]["roles"] == []
    assert [(e.action, e.actor) for e in actions(db)] == [
        ("member.grant", "owner@example.com"),
        ("member.revoke", "nl@example.com"),
    ]


def test_manual_roles_survive_the_entra_resync(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    # dev has developer on team-platform from config; give the same role manually, and node_admin elsewhere.
    assert grant(client, OWNER, "team-platform", "developer", email="dev@example.com").status_code == 200
    assert grant(client, OWNER, "team-data", "node_admin", email="dev@example.com").status_code == 200
    assert roles_of(client, DEV) == {("team-platform", "developer"), ("team-data", "node_admin")}

    # Removed from every Entra group: the next login drops the config role only.
    without_groups = entra_token("dev@example.com", [])
    assert roles_of(client, without_groups) == {("team-platform", "developer"), ("team-data", "node_admin")}
    db.expire_all()
    rows = {(m.role, m.source) for m in db.scalars(select(Member).where(Member.user_id == people["dev"]))}
    assert rows == {("developer", "manual"), ("node_admin", "manual")}
    change = db.scalar(
        select(AuditLog).where(AuditLog.action == "role.change").order_by(AuditLog.id.desc()).limit(1)
    )
    assert change is not None and change.details["removed"] == ["developer@team-platform"]

    # Back in the group: both sources again; revoking the manual role leaves the config one.
    assert roles_of(client, DEV) == {("team-platform", "developer"), ("team-data", "node_admin")}
    client.delete(f"/v1/nodes/team-platform/members/{people['dev']}/roles/developer", headers=auth(OWNER))
    assert roles_of(client, DEV) == {("team-platform", "developer"), ("team-data", "node_admin")}
    assert roles_of(client, without_groups) == {("team-data", "node_admin")}


def test_a_manual_role_gives_a_default_team_that_the_resync_keeps(
    client: TestClient, people: dict[str, uuid.UUID]
) -> None:
    assert me(client, entra_token(TARGET))["default_node"] is None
    grant(client, OWNER, "team-data", "developer")
    assert me(client, entra_token(TARGET))["default_node"] == "team-data"  # after an Entra re-sync too
    # A config default still wins.
    assert me(client, entra_token(TARGET, ["grp-platform"]))["default_node"] == "team-platform"
    client.delete(f"/v1/nodes/team-data/members/{people['target']}/roles/developer", headers=auth(OWNER))
    assert me(client, entra_token(TARGET))["default_node"] is None


# --- invites ----------------------------------------------------------------------------------------------


def test_an_invite_without_mail_returns_the_link_once_and_stores_only_its_hash(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    response = invite(client, NL_ADMIN, "team-data", "developer", email=" New@Example.com ")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["delivered"] is False
    token = token_of(response)
    assert body["invitation"]["email"] == "new@example.com"
    assert body["invitation"]["status"] == "pending"
    row = db.scalar(select(Invitation))
    assert row is not None and row.token_hash == hash_token(token) and token not in row.token_hash
    assert row.expires_at - row.created_at == timedelta(days=7)

    listed = client.get("/v1/nodes/team-data/members", headers=auth(NL_ADMIN)).json()["invitations"]
    assert [(i["email"], i["role"], i["invited_by"]) for i in listed] == [
        ("new@example.com", "developer", "nl@example.com")
    ]
    assert "accept_url" not in listed[0] and token not in str(listed)
    [entry] = actions(db)
    assert (entry.action, entry.target, entry.details["delivery"]) == (
        "member.invite",
        "new@example.com",
        "link",
    )
    assert token not in str(entry.details)


def test_the_console_transport_logs_the_link_and_nothing_else_does(
    client: TestClient, people: dict[str, uuid.UUID], settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    settings.mail_transport = "console"
    caplog.set_level(logging.DEBUG)
    response = invite(client, OWNER, "team-data", "auditor")
    body = response.json()
    assert (body["delivered"], body["accept_url"]) == (True, None)
    with_link = [r for r in caplog.records if "/invite/tinv_" in r.getMessage()]
    assert [(r.name, r.levelno) for r in with_link] == [("tempa.mail", logging.INFO)]
    token = with_link[0].getMessage().split("/invite/")[1].split()[0]
    assert sum(token in r.getMessage() for r in caplog.records) == 1
    assert "new@example.com" in with_link[0].getMessage()


class Recorder:
    name = "recorder"

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[OutgoingMail] = []
        self.fail = fail

    def send(self, mail: OutgoingMail, sender: str) -> None:
        if self.fail:
            raise MailError("smtp down")
        self.sent.append(mail)


def test_a_transport_gets_the_mail_and_a_failing_one_falls_back_to_the_link(
    app: FastAPI, client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    recorder = Recorder()
    app.dependency_overrides[get_mail_transport] = lambda: recorder
    assert invite(client, OWNER, "team-data", "developer").json()["accept_url"] is None
    [mail] = recorder.sent
    assert mail.to == "new@example.com" and mail.subject.startswith("You are invited to ")
    assert "owner@example.com invited you" in mail.body and "/invite/tinv_" in mail.body

    app.dependency_overrides[get_mail_transport] = lambda: Recorder(fail=True)
    failed = invite(client, OWNER, "team-data", "developer", email="other@example.com")
    assert failed.status_code == 201 and failed.json()["delivered"] is False
    token_of(failed)


def test_accepting_with_the_token_grants_the_role_once(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    token = token_of(invite(client, NL_ADMIN, "team-data", "team_lead", email="someone.else@example.com"))
    # The invited person signs in with the token and accepts it (the address is theirs, TEMPA-222).
    newcomer = entra_token("someone.else@example.com")
    response = accept(client, newcomer, token)
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] == {
        "node": "team-data",
        "path": "devleaps.opco-nl.team-data",
        "role": "team_lead",
        "granted": True,
    }
    assert roles_of(client, newcomer) == {("team-data", "team_lead")}
    db.expire_all()
    row = db.scalar(select(Invitation))
    assert row is not None and row.status == "accepted" and row.accepted_by is not None

    again = accept(client, entra_token(TARGET), token)
    assert again.status_code == 410 and "already used" in again.json()["detail"]
    assert ("team-data", "team_lead") not in roles_of(client, entra_token(TARGET))

    entries = [(e.action, e.actor, e.details.get("via")) for e in actions(db)]
    assert entries == [
        ("member.invite", "nl@example.com", None),
        ("member.invite_accept", "someone.else@example.com", "token"),
        ("member.grant", "someone.else@example.com", None),
    ]
    assert token not in str([e.details for e in actions(db)])
    assert client.get("/v1/nodes/team-data/members", headers=auth(OWNER)).json()["invitations"] == []


def test_an_expired_invite_is_not_pending_and_cannot_be_accepted(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    token = token_of(invite(client, OWNER, "team-data", "developer"))
    db.execute(update(Invitation).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert client.get("/v1/nodes/team-data/members", headers=auth(OWNER)).json()["invitations"] == []
    response = accept(client, entra_token(TARGET), token)
    assert response.status_code == 410 and "expired" in response.json()["detail"]
    assert roles_of(client, entra_token(TARGET)) == set()


def test_unknown_tokens_and_revoked_invites(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    assert accept(client, OWNER, "tinv_not-a-real-token").status_code == 404
    token = token_of(invite(client, OWNER, "team-data", "platform_owner"))
    invitation_id = client.get("/v1/nodes/team-data/members", headers=auth(OWNER)).json()["invitations"][0][
        "id"
    ]
    # A node admin may not withdraw an invite for a role above their own.
    assert client.post(f"/v1/invitations/{invitation_id}/revoke", headers=auth(NL_ADMIN)).status_code == 403
    revoked = client.post(f"/v1/invitations/{invitation_id}/revoke", headers=auth(OWNER))
    assert revoked.status_code == 200 and revoked.json()["invitation"]["status"] == "revoked"
    assert client.post(f"/v1/invitations/{invitation_id}/revoke", headers=auth(OWNER)).status_code == 409
    assert client.post(f"/v1/invitations/{uuid.uuid4()}/revoke", headers=auth(OWNER)).status_code == 404
    response = accept(client, entra_token(TARGET), token)
    assert response.status_code == 410 and "withdrawn" in response.json()["detail"]
    assert [e.action for e in actions(db)] == ["member.invite", "member.invite_revoke"]


def test_inviting_again_replaces_the_pending_invite(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    first = token_of(invite(client, OWNER, "team-data", "developer"))
    second = token_of(invite(client, OWNER, "team-data", "developer"))
    assert accept(client, entra_token(TARGET), first).status_code == 410
    assert accept(client, entra_token(TARGET), second, confirm=True).status_code == 200
    replaced = actions(db)[1]
    assert replaced.action == "member.invite" and len(replaced.details["replaces"]) == 1


# --- accepting at sign-in ---------------------------------------------------------------------------------


MANAGED = "managed"


def login(
    email: str,
    *,
    verified: bool,
    provider: str = "google",
    subject: str | None = None,
    hd: str | None = MANAGED,
) -> ProviderIdentity:
    """A login; a Google one is by default a Google Workspace account of its address's domain (`hd`,
    TEMPA-062), so it may join through that domain. `hd=None` is a personal Google account."""
    hosted = (email.rpartition("@")[2].lower() if hd == MANAGED else hd) if provider == "google" else None
    return ProviderIdentity(
        provider=provider,
        subject=subject or f"sub-{email}",
        email=email,
        email_verified=verified,
        hosted_domain=hosted,
    )


def signed_in(
    owner_engine: Engine, identity: ProviderIdentity, tenant: str = "devleaps"
) -> set[tuple[str, str]]:
    """Sign in like a request would, and return the user's roles as (node, role, source) on its nodes."""
    with Session(owner_engine, expire_on_commit=False) as session:
        result = sign_in(session, identity, tenant)
        session.commit()
        rows = session.execute(
            select(Node.key, Member.role, Member.source)
            .join(Node, Node.id == Member.node_id)
            .where(Member.user_id == result.user.id)
        ).all()
        return {(r.key, f"{r.role}/{r.source}") for r in rows}


def test_a_verified_email_accepts_pending_invites_at_sign_in(
    client: TestClient, people: dict[str, uuid.UUID], owner_engine: Engine, db: Session
) -> None:
    invite(client, OWNER, "team-data", "developer", email="new@example.com")
    invite(client, OWNER, "opco-sr", "auditor", email="new@example.com")
    invite(client, OWNER, "team-platform", "developer", email="someone@example.com")
    assert signed_in(owner_engine, login("NEW@example.com", verified=True)) == {
        ("team-data", "developer/manual"),
        ("opco-sr", "auditor/manual"),
    }
    vias = [e.details["via"] for e in actions(db) if e.action == "member.invite_accept"]
    assert vias == ["verified_email", "verified_email"]
    # Accepted once: the next sign-in accepts nothing more.
    assert len(signed_in(owner_engine, login("NEW@example.com", verified=True))) == 2
    assert len(actions(db, "member.invite_accept")) == 2


def test_an_unverified_email_never_accepts_an_invite(
    client: TestClient, people: dict[str, uuid.UUID], owner_engine: Engine, db: Session
) -> None:
    token = token_of(invite(client, OWNER, "team-data", "developer", email="new@example.com"))
    assert signed_in(owner_engine, login("new@example.com", verified=False)) == set()
    # Entra e-mails are never verified (TEMPA-060): an Entra sign-in with that address accepts nothing either.
    assert roles_of(client, entra_token("new@example.com")) == set()
    db.expire_all()
    row = db.scalar(select(Invitation))
    assert row is not None and row.status == "pending"
    # The link still works.
    assert accept(client, entra_token("new@example.com"), token).status_code == 200


def test_a_changed_address_never_accepts_an_invite(
    client: TestClient, people: dict[str, uuid.UUID], owner_engine: Engine, db: Session
) -> None:
    """An existing identity whose e-mail changes is stored unverified (TEMPA-060), so it cannot pick up an
    invite meant for the new address."""
    assert signed_in(owner_engine, login("mine@example.com", verified=True, subject="s1")) == set()
    invite(client, OWNER, "team-data", "developer", email="victim@example.com")
    assert signed_in(owner_engine, login("victim@example.com", verified=True, subject="s1")) == set()
    db.expire_all()
    identity = db.scalar(select(Identity).where(Identity.subject == "s1"))
    assert identity is not None and identity.email_verified is False


def test_an_expired_invite_is_not_accepted_at_sign_in(
    client: TestClient, people: dict[str, uuid.UUID], owner_engine: Engine, db: Session
) -> None:
    invite(client, OWNER, "team-data", "developer")
    db.execute(update(Invitation).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
    db.commit()
    assert signed_in(owner_engine, login("new@example.com", verified=True)) == set()


# --- tenants ----------------------------------------------------------------------------------------------


@pytest.fixture
def acme(app: FastAPI, client: TestClient, db: Session, published: ConfigVersion, tmp_path: Path) -> str:
    """A second tenant with the same node keys, its own Entra directory and a signed-in owner."""
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    db.add(Tenant(id="acme", name="acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    token = entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)
    assert me(client, token)["tenant"] == "acme"
    return token


def test_tenants_never_see_each_others_members_or_invites(
    client: TestClient, people: dict[str, uuid.UUID], acme: str, owner_engine: Engine, db: Session
) -> None:
    devleaps_token = token_of(invite(client, OWNER, "team-data", "developer", email="new@example.com"))
    grant(client, OWNER, "team-data", "developer")
    acme_view = client.get("/v1/nodes/team-data/members", headers=auth(acme)).json()
    assert (acme_view["members"], acme_view["invitations"]) == ([], [])

    # acme cannot use, revoke or grant across: the other tenant's ids and users are not there.
    invitation_id = db.scalar(select(Invitation.id))
    assert client.post(f"/v1/invitations/{invitation_id}/revoke", headers=auth(acme)).status_code == 404
    assert grant(client, acme, "team-data", "developer", email=TARGET).status_code == 404
    revoke = client.delete(
        f"/v1/nodes/team-data/members/{people['target']}/roles/developer", headers=auth(acme)
    )
    assert revoke.status_code == 404

    # A verified sign-in to acme with the invited address accepts nothing of devleaps'.
    assert signed_in(owner_engine, login("new@example.com", verified=True), tenant="acme") == set()

    # Row-level security underneath: a session bound to acme sees no devleaps invites or members.
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        assert session.scalars(select(Invitation)).all() == []
        assert session.scalar(select(Member).where(Member.user_id == people["target"])) is None
    with Session(owner_engine) as session:
        bind_tenant(session, "devleaps")
        assert len(session.scalars(select(Invitation)).all()) == 1

    # The token is the proof, in its own tenant only (TEMPA-066): acme's owner, holding devleaps' token, joins
    # devleaps; nothing of devleaps' reaches acme.
    joined = accept(client, acme, devleaps_token, confirm=True)
    assert joined.status_code == 200 and joined.json()["tenant"] == "devleaps"
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        assert session.scalars(select(Invitation)).all() == []


def test_an_invite_token_works_in_its_own_tenant(
    client: TestClient, people: dict[str, uuid.UUID], acme: str, db: Session
) -> None:
    acme_invite = invite(client, acme, "team-data", "developer", email="new@example.com")
    assert acme_invite.status_code == 201
    row = db.scalar(select(Invitation))
    assert row is not None and row.tenant_id == "acme"
    # Signed in through devleaps' directory, the person joins acme (TEMPA-066, tests/test_several_tenants.py).
    accepted = accept(client, entra_token("new@example.com"), token_of(acme_invite))
    assert accepted.status_code == 200
    assert (accepted.json()["tenant"], accepted.json()["accepted"]["node"]) == ("acme", "team-data")
    assert (
        accept(
            client, entra_token("new@example.com", tenant=ACME_ENTRA_TENANT), token_of(acme_invite)
        ).status_code
        == 410
    )


def test_users_of_the_tenant_are_found_by_email_only_within_it(
    client: TestClient, people: dict[str, uuid.UUID], acme: str
) -> None:
    me(client, entra_token(TARGET, tenant=ACME_ENTRA_TENANT))  # the same address signs in to acme too
    assert grant(client, OWNER, "team-data", "developer").status_code == 200
    assert roles_of(client, entra_token(TARGET, tenant=ACME_ENTRA_TENANT)) == set()
    assert roles_of(client, entra_token(TARGET)) == {("team-data", "developer")}


def test_tests_never_send_mail_by_default(settings: Settings) -> None:
    assert settings.mail_transport == "none"


# --- MCP --------------------------------------------------------------------------------------------------


def test_the_mcp_tools_do_what_the_ui_does_and_are_audited_as_mcp(
    client: TestClient, people: dict[str, uuid.UUID], db: Session
) -> None:
    ok, granted = mcp(client, NL_ADMIN, "grant_role", node="team-data", email=TARGET, role="developer")
    assert ok and granted["changed"] is True
    ok, text = mcp(client, NL_ADMIN, "grant_role", node="team-data", email=TARGET, role="platform_owner")
    assert not ok and "403: " in text
    ok, invited = mcp(
        client, NL_ADMIN, "invite_member", node="team-data", email="new@example.com", role="auditor"
    )
    assert ok and invited["accept_url"].startswith("http://127.0.0.1:3100/invite/tinv_")
    ok, listed = mcp(client, LEAD, "list_members", node="team-platform")
    assert ok and {m["email"] for m in listed["members"]} == {"dev@example.com", "lead@example.com"}
    ok, listed = mcp(client, NL_ADMIN, "list_members", node="team-data")
    assert ok and [i["email"] for i in listed["invitations"]] == ["new@example.com"]
    ok, _ = mcp(client, NL_ADMIN, "revoke_invite", invitation_id=listed["invitations"][0]["id"])
    assert ok
    ok, revoked = mcp(client, NL_ADMIN, "revoke_role", node="team-data", user=TARGET, role="developer")
    assert ok and revoked["member"]["roles"] == []
    ok, text = mcp(
        client, NL_ADMIN, "revoke_role", node="team-platform", user="lead@example.com", role="team_lead"
    )
    assert not ok and "409: " in text
    ok, text = mcp(
        client, NL_ADMIN, "revoke_role", node="team-data", user="ghost@x.example", role="developer"
    )
    assert not ok and "404: " in text
    assert [(e.action, e.channel) for e in actions(db)] == [
        ("member.grant", "mcp"),
        ("member.invite", "mcp"),
        ("member.invite_revoke", "mcp"),
        ("member.revoke", "mcp"),
    ]
