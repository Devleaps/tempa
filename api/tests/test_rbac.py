"""Entra ID login and node-scoped RBAC (TEMPA-010).

The fixture tree: devleaps → opco-nl → dept-delivery → team-platform, devleaps → opco-nl → team-data and
devleaps → opco-sr. Entra groups in the fixture: grp-platform-owners (platform_owner, tenant),
grp-auditors (auditor, tenant), grp-nl-admins (node_admin, opco-nl), grp-platform (developer, default,
team-platform), grp-platform-leads (team_lead, team-platform), grp-data (developer, default, team-data).
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Binding, Permission, Principal
from tempa_api.db.models import ConfigVersion, Member, User
from tests.auth_helpers import auth, entra_token

LEAD = entra_token("lead@example.com", ["grp-platform", "grp-platform-leads"])
DEV = entra_token("dev@example.com", ["grp-data"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])


def node_ids(client: TestClient, token: str) -> list[str]:
    response = client.get("/v1/nodes", headers=auth(token))
    assert response.status_code == 200, response.text
    return [n["id"] for n in response.json()["nodes"]]


# --- principal logic (no database) ------------------------------------------------------------------------


def principal(*bindings: tuple[tuple[str, ...], str]) -> Principal:
    return Principal(
        user_id=uuid.uuid4(),
        tenant_id="devleaps",
        email="x@example.com",
        bindings=tuple(Binding(path=p, role=r) for p, r in bindings),
    )


def test_role_applies_to_subtree_only() -> None:
    p = principal((("devleaps", "opco-nl"), "team_lead"))
    assert p.can(Permission.TREE_READ, ("devleaps", "opco-nl", "team-data"))
    assert p.can(Permission.TREE_READ, ("devleaps", "opco-nl"))
    assert not p.can(Permission.TREE_READ, ("devleaps",))
    assert not p.can(Permission.TREE_READ, ("devleaps", "opco-sr"))
    assert not p.can(Permission.TREE_READ, ("devleaps", "opco-nlx"))


@pytest.mark.parametrize(
    ("role", "permission", "allowed"),
    [
        ("platform_owner", Permission.CONFIG_ROLLBACK, True),
        ("node_admin", Permission.DEVICE_REVOKE, True),
        ("node_admin", Permission.CONFIG_ROLLBACK, False),
        ("team_lead", Permission.KPI_READ, True),
        ("team_lead", Permission.AUDIT_READ, False),
        ("auditor", Permission.AUDIT_READ, True),
        ("auditor", Permission.DEVICE_REVOKE, False),
        ("standards_owner", Permission.PROFILE_READ, True),
        ("standards_owner", Permission.KPI_READ, False),
        ("developer", Permission.TREE_READ, False),
    ],
)
def test_role_permissions(role: str, permission: Permission, allowed: bool) -> None:
    assert principal((("devleaps",), role)).can(permission, ("devleaps", "opco-nl")) is allowed


def test_scopes_collapse_nested_bindings() -> None:
    p = principal(
        (("devleaps", "opco-nl", "team-data"), "team_lead"), (("devleaps", "opco-nl"), "node_admin")
    )
    assert p.scopes(Permission.TREE_READ) == [("devleaps", "opco-nl")]
    assert p.scopes(Permission.DEVICE_REVOKE) == [("devleaps", "opco-nl")]
    assert p.scopes(Permission.CONFIG_ROLLBACK) == []


# --- tokens -------------------------------------------------------------------------------------------------


def test_requires_a_token(client: TestClient) -> None:
    assert client.get("/v1/nodes").status_code == 401


@pytest.mark.parametrize(
    "token",
    [
        entra_token("x@example.com", audience="api://someone-else"),
        entra_token("x@example.com", tenant="99999999-0000-0000-0000-000000000000"),
        entra_token("x@example.com", expires_in=-60),
        "eyJhbGciOiJIUzI1NiJ9.e30.bad",
    ],
)
def test_rejects_bad_tokens(client: TestClient, token: str) -> None:
    response = client.get("/v1/me", headers=auth(token))
    assert response.status_code == 401


def test_rejects_token_signed_by_another_key(client: TestClient) -> None:
    from cryptography.hazmat.primitives.asymmetric import rsa

    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert client.get("/v1/me", headers=auth(entra_token("x@example.com", key=other))).status_code == 401


# --- login syncs user and roles from node.yaml groups ------------------------------------------------------


def test_login_syncs_roles_from_node_groups(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    me = client.get("/v1/me", headers=auth(LEAD)).json()
    assert me["email"] == "lead@example.com"
    assert me["default_node"] == "team-platform"
    assert {(r["node"], r["role"]) for r in me["roles"]} == {
        ("team-platform", "developer"),
        ("team-platform", "team_lead"),
    }
    user = db.scalar(select(User).where(User.email == "lead@example.com"))
    assert user is not None
    assert len(db.scalars(select(Member).where(Member.user_id == user.id)).all()) == 2


def test_group_removed_in_entra_removes_role(client: TestClient, published: ConfigVersion) -> None:
    client.get("/v1/me", headers=auth(LEAD))
    demoted = entra_token("lead@example.com", ["grp-platform"])
    roles = client.get("/v1/me", headers=auth(demoted)).json()["roles"]
    assert [(r["node"], r["role"]) for r in roles] == [("team-platform", "developer")]


def test_bootstrap_admin_before_any_config(client: TestClient, app, settings) -> None:  # type: ignore[no-untyped-def]
    settings.bootstrap_admins = ["Owner@Example.com"]
    me = client.get("/v1/me", headers=auth(entra_token("owner@example.com"))).json()
    assert me["roles"] == [{"node": "devleaps", "path": "devleaps", "role": "platform_owner"}]


# --- scope on admin endpoints -------------------------------------------------------------------------------


def test_team_lead_sees_only_their_team(client: TestClient, published: ConfigVersion) -> None:
    assert node_ids(client, LEAD) == ["team-platform"]


def test_team_lead_cannot_read_another_team(client: TestClient, published: ConfigVersion) -> None:
    assert client.get("/v1/nodes/team-platform", headers=auth(LEAD)).status_code == 200
    assert client.get("/v1/nodes/team-data", headers=auth(LEAD)).status_code == 403
    assert client.get("/v1/nodes/opco-nl", headers=auth(LEAD)).status_code == 403
    assert client.get("/v1/nodes/devleaps", headers=auth(LEAD)).status_code == 403


def test_node_admin_sees_their_opco_subtree(client: TestClient, published: ConfigVersion) -> None:
    assert node_ids(client, NL_ADMIN) == ["opco-nl", "dept-delivery", "team-platform", "team-data"]
    assert client.get("/v1/nodes/opco-sr", headers=auth(NL_ADMIN)).status_code == 403


@pytest.mark.parametrize("token", [OWNER, AUDITOR])
def test_tenant_roles_see_everything(client: TestClient, published: ConfigVersion, token: str) -> None:
    assert len(node_ids(client, token)) == 6


def test_developer_has_no_admin_access(client: TestClient, published: ConfigVersion) -> None:
    assert client.get("/v1/me", headers=auth(DEV)).status_code == 200
    assert client.get("/v1/nodes", headers=auth(DEV)).status_code == 403
    assert client.get("/v1/nodes/team-data", headers=auth(DEV)).status_code == 403


def test_unknown_node_is_404(client: TestClient, published: ConfigVersion) -> None:
    assert client.get("/v1/nodes/nope", headers=auth(OWNER)).status_code == 404


def test_nodes_include_repos(client: TestClient, published: ConfigVersion) -> None:
    node = client.get("/v1/nodes/team-platform", headers=auth(OWNER)).json()
    assert node == {
        "id": "team-platform",
        "kind": "team",
        "name": "Platform",
        "parent": "dept-delivery",
        "path": "devleaps.opco-nl.dept-delivery.team-platform",
        "repos": ["github.com/devleaps/billing-api", "github.com/devleaps/shop"],
        "source": "nodes/opco-nl/dept-delivery/team-platform/node.yaml",
    }
    nodes = {n["id"]: n for n in client.get("/v1/nodes", headers=auth(OWNER)).json()["nodes"]}
    assert nodes["devleaps"]["source"] == "tenant.yaml"
    assert nodes["opco-sr"]["source"] == "nodes/opco-sr/node.yaml"


def test_groups_emitted_as_roles_are_read(client: TestClient, published: ConfigVersion) -> None:
    """The azure-sso module emits ID-token groups in the roles claim; the device page reads ID tokens."""
    from tests.auth_helpers import ENTRA_TENANT, verifier

    token = entra_token("lead@example.com", [])
    import jwt

    claims = jwt.decode(token, options={"verify_signature": False})
    claims["roles"] = ["grp-platform-leads"]
    del claims["groups"]
    from tests.auth_helpers import _KEY

    reissued = jwt.encode(claims, _KEY, algorithm="RS256")
    assert verifier().verify(reissued).groups == frozenset({"grp-platform-leads"})
    assert ENTRA_TENANT
