"""Login with Microsoft for any organisation (TEMPA-061): a multi-tenant Entra app.

`TEMPA_ENTRA_MULTI_TENANT=true` accepts Entra tokens from every directory, checking each token's issuer
against its own `tid`. A directory no tenant claims enters a tenant like a Google or GitHub login (invite,
memberships, verified domain), never with its groups, and never as an operator or bootstrap admin. An Entra
e-mail counts as verified only with `xms_edov` and a directory or domain Tempa trusts.

Directories: `devleaps` (home, ENTRA_TENANT), `acme` (ACME_ENTRA_TENANT, assigned to tenant acme by the
operators) and Contoso (CONTOSO, assigned to nobody).
"""

import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.entra import COMMON_KEYS, MSA_DIRECTORY, EntraClaims, EntraVerifier, InvalidToken
from tempa_api.auth.oidc import EntraOidc
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, DeviceAuthorization, Identity, Node, Tenant, TenantDomain, User
from tempa_api.routes.device import DEVICE_GRANT, get_code_exchanger
from tempa_api.tenancy import entra_email_trusted
from tests import auth_helpers
from tests.auth_helpers import (
    ACME_ENTRA_TENANT,
    AUDIENCE,
    ENTRA_TENANT,
    FakeKeys,
    auth,
    confirmed,
    entra_token,
    multi_tenant_verifier,
    verifier,
)
from tests.conftest import publish_config
from tests.test_tenant_isolation import acme_config

CONTOSO = "c0c0c0c0-1111-4222-8333-444455556666"
"""An Entra directory no tenant on the installation claims."""
SECRET = "test-token-secret-0123456789abcdef-xyz"
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
ACME_OWNER = entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)
NO_ORGANISATION = "not part of a Tempa organisation yet"


def contoso(
    email: str = "dev@contoso.example",
    groups: list[str] | None = None,
    *,
    edov: bool | None = None,
    oid: str = "oid-contoso-dev",
    **kwargs: Any,
) -> str:
    """A token from the Contoso directory; `edov` sets `xms_edov` and an `email` claim (the user name)."""
    extra = {"xms_edov": edov, "email": email} if edov is not None else {}
    return entra_token(
        email, groups, tenant=CONTOSO, oid=oid, extra=extra | kwargs.pop("extra", {}), **kwargs
    )


def me(client: TestClient, token: str, tenant: str | None = None) -> Any:
    headers = auth(token) | ({"X-Tempa-Tenant": tenant} if tenant else {})
    return client.get("/v1/me", headers=headers)


def roles(client: TestClient, token: str, tenant: str | None = None) -> set[tuple[str, str]]:
    response = me(client, token, tenant)
    assert response.status_code == 200, response.text
    return {(r["node"], r["role"]) for r in response.json()["roles"]}


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """Over https: the device page's organisation choice keeps its state in a Secure cookie."""
    with TestClient(app, base_url="https://tempa.test") as c:
        yield c


@pytest.fixture
def multi(app: FastAPI, settings: Settings) -> Settings:
    settings.entra_multi_tenant = True
    app.dependency_overrides[get_entra_verifier] = multi_tenant_verifier
    return settings


@pytest.fixture
def world(multi: Settings, client: TestClient, db: Session, published: ConfigVersion, tmp_path: Path) -> None:
    """devleaps and acme with live configs and their owners signed in; Contoso belongs to nobody."""
    db.add(Tenant(id="acme", name="Acme", platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]}))
    db.commit()
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    for token in (OWNER, ACME_OWNER):
        assert me(client, token).status_code == 200


def invite(
    client: TestClient, owner: str, email: str, role: str = "team_lead", node: str = "team-data"
) -> str:
    response = client.post(
        f"/v1/nodes/{node}/invitations", json={"email": email, "role": role}, headers=auth(owner)
    )
    assert response.status_code == 201, response.text
    return str(response.json()["accept_url"].rsplit("/", 1)[1])


def accept(client: TestClient, token: str, invite_token: str) -> Any:
    return client.post("/v1/invitations/accept", json={"token": invite_token}, headers=auth(token))


def verified_domain(db: Session, tenant: str, domain: str, policy: str = "join") -> None:
    node_id = db.scalar(select(Node.id).where(Node.tenant_id == tenant, Node.key == "team-data"))
    db.add(
        TenantDomain(
            tenant_id=tenant,
            domain=domain,
            token="t",
            status="verified",
            join_policy=policy,
            default_node_id=node_id,
            created_by="owner@acme.example",
        )
    )
    db.commit()


def users_of(db: Session, email: str) -> dict[str, User]:
    db.expire_all()
    return {u.tenant_id: u for u in db.scalars(select(User).where(User.email == email))}


def identity_verified(db: Session, directory: str, oid: str) -> bool | None:
    db.expire_all()
    return db.scalar(
        select(Identity.email_verified).where(
            Identity.provider == "entra", Identity.subject == f"{directory}/{oid}"
        )
    )


# --- verification ------------------------------------------------------------------------------------------


def test_multi_tenant_is_off_by_default(settings: Settings) -> None:
    assert Settings().entra_multi_tenant is False
    assert get_entra_verifier(settings) is not None
    assert get_entra_verifier(settings).multi_tenant is False  # type: ignore[union-attr]


def test_the_setting_switches_the_verifier_to_the_common_keys(settings: Settings) -> None:
    settings.entra_multi_tenant = True
    v = get_entra_verifier(settings)
    assert v is not None and v.multi_tenant is True and v.jwks_url == COMMON_KEYS
    settings.entra_multi_tenant = False
    single = get_entra_verifier(settings)
    assert single is not None and single.jwks_url.endswith(f"/{ENTRA_TENANT}/discovery/v2.0/keys")


def test_off_a_token_of_another_directory_is_refused() -> None:
    with pytest.raises(InvalidToken, match="issuer"):
        verifier().verify(contoso())


def test_on_tokens_of_every_directory_are_verified_with_their_own_directory() -> None:
    v = multi_tenant_verifier()
    assert v.verify(entra_token("a@example.com")).tenant_id == ENTRA_TENANT
    claims = v.verify(contoso(groups=["grp-x"]))
    assert (claims.tenant_id, claims.email, claims.subject) == (
        CONTOSO,
        "dev@contoso.example",
        "oid-contoso-dev",
    )
    assert claims.groups == frozenset({"grp-x"})


def test_on_the_v1_issuer_form_is_accepted() -> None:
    token = contoso(issuer=f"https://sts.windows.net/{CONTOSO}/")
    assert multi_tenant_verifier().verify(token).tenant_id == CONTOSO


@pytest.mark.parametrize(
    "issuer",
    [
        f"https://login.microsoftonline.com/{ACME_ENTRA_TENANT}/v2.0",  # another directory than the tid
        f"https://sts.windows.net/{ACME_ENTRA_TENANT}/",
        "https://login.microsoftonline.com/common/v2.0",
        "https://login.microsoftonline.com/{tenantid}/v2.0",
        f"https://evil.example/{CONTOSO}/v2.0",
        f"https://login.microsoftonline.com/{CONTOSO}/v2.0/",
    ],
)
def test_on_an_issuer_that_is_not_the_tokens_own_directory_is_refused(issuer: str) -> None:
    with pytest.raises(InvalidToken, match="issued by its own"):
        multi_tenant_verifier().verify(contoso(issuer=issuer))


def test_on_personal_microsoft_accounts_are_refused() -> None:
    token = entra_token("someone@outlook.com", tenant=MSA_DIRECTORY)
    with pytest.raises(InvalidToken, match="personal Microsoft accounts"):
        multi_tenant_verifier().verify(token)


@pytest.mark.parametrize("tid", [None, "", "contoso", "C0C0C0C0-1111-4222-8333-444455556666", "common"])
def test_on_a_token_without_a_proper_directory_is_refused(tid: str | None) -> None:
    token = contoso(extra={"tid": tid})
    with pytest.raises(InvalidToken):
        multi_tenant_verifier().verify(token)


def test_on_audience_expiry_and_signature_are_checked_as_before() -> None:
    v = multi_tenant_verifier()
    with pytest.raises(InvalidToken):
        v.verify(contoso(audience="api://someone-else"))
    with pytest.raises(InvalidToken):
        v.verify(contoso(expires_in=-60))
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(InvalidToken):
        v.verify(contoso(key=other_key))
    now = int(time.time())
    no_oid = jwt.encode(
        {
            "iss": f"https://login.microsoftonline.com/{CONTOSO}/v2.0",
            "aud": AUDIENCE,
            "tid": CONTOSO,
            "exp": now + 60,
        },
        auth_helpers._KEY,
        algorithm="RS256",
    )
    with pytest.raises(InvalidToken):
        v.verify(no_oid)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"xms_edov": True, "email": "dev@contoso.example"}, True),
        ({"xms_edov": "true", "email": "DEV@contoso.example"}, True),
        ({"xms_edov": "1", "email": "dev@contoso.example"}, True),
        ({"xms_edov": 1, "email": "dev@contoso.example"}, True),
        ({"xms_edov": False, "email": "dev@contoso.example"}, False),
        ({"xms_edov": "false", "email": "dev@contoso.example"}, False),
        ({"xms_edov": 0, "email": "dev@contoso.example"}, False),
        ({"email": "dev@contoso.example"}, False),  # the optional claim is not configured
        ({"xms_edov": True}, False),  # no email claim: xms_edov is about that claim
        ({"xms_edov": True, "email": "other@contoso.example"}, False),  # not the address Tempa uses
    ],
)
def test_xms_edov_vouches_only_for_the_address_tempa_uses(extra: dict[str, Any], expected: bool) -> None:
    claims = multi_tenant_verifier().verify(contoso(extra=extra))
    assert claims.email_domain_verified is expected


def test_the_device_page_signs_in_through_the_organizations_authority(settings: Settings) -> None:
    single = EntraOidc(ENTRA_TENANT, "client", "secret")
    assert (
        single.authorize_endpoint == f"https://login.microsoftonline.com/{ENTRA_TENANT}/oauth2/v2.0/authorize"
    )
    assert single.verifier.multi_tenant is False
    multi = EntraOidc(ENTRA_TENANT, "client", "secret", multi_tenant=True)
    assert multi.authorize_endpoint == "https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize"
    assert multi.token_endpoint == "https://login.microsoftonline.com/organizations/oauth2/v2.0/token"
    assert multi.verifier.multi_tenant is True and multi.verifier.audiences == ["client"]

    settings.entra_client_id, settings.entra_client_secret = "client-a", "secret-a"
    assert "organizations" not in get_code_exchanger(settings).authorize_endpoint  # type: ignore[union-attr]
    settings.entra_multi_tenant = True
    assert "/organizations/" in get_code_exchanger(settings).authorize_endpoint  # type: ignore[union-attr]


# --- the verified-e-mail rule ------------------------------------------------------------------------------


def _claims(edov: bool) -> EntraClaims:
    return EntraClaims("oid", CONTOSO, "dev@contoso.example", None, frozenset(), email_domain_verified=edov)


@pytest.mark.parametrize(
    ("edov", "directory_tenant", "domain_verified", "expected"),
    [
        (False, None, False, False),
        (False, "acme", True, False),  # never without xms_edov
        (True, None, False, False),  # an unassigned directory and an unproven domain
        (True, "acme", False, True),  # a directory the operators assigned
        (True, None, True, True),  # a domain a tenant proved to Tempa
    ],
)
def test_the_entra_verified_email_rule(
    edov: bool, directory_tenant: str | None, domain_verified: bool, expected: bool
) -> None:
    assert (
        entra_email_trusted(
            _claims(edov), directory_tenant=directory_tenant, domain_verified_in_tempa=domain_verified
        )
        is expected
    )


# --- multi-tenant off: unchanged -------------------------------------------------------------------------


def test_off_the_api_refuses_another_directorys_token(client: TestClient, published: ConfigVersion) -> None:
    response = me(client, contoso())
    assert response.status_code == 401
    assert "issuer" in response.json()["detail"]
    assert me(client, OWNER).json()["tenant"] == "devleaps"


# --- multi-tenant on: tenants -------------------------------------------------------------------------------


def test_a_mapped_directory_enters_its_tenant_with_its_groups(client: TestClient, world: None) -> None:
    assert me(client, ACME_OWNER).json()["tenant"] == "acme"
    assert ("acme", "platform_owner") in roles(client, ACME_OWNER)
    assert me(client, OWNER).json()["tenant"] == "devleaps"


def test_an_unmapped_directory_without_a_tenant_is_refused_and_nothing_is_created(
    client: TestClient, world: None, db: Session
) -> None:
    response = me(client, contoso(groups=["grp-platform-owners"]))
    assert response.status_code == 403
    assert NO_ORGANISATION in response.json()["detail"]
    assert "not connected to a Tempa tenant" in response.json()["detail"]
    assert users_of(db, "dev@contoso.example") == {}
    assert db.scalar(select(Identity).where(Identity.subject.like(f"{CONTOSO}/%"))) is None
    assert db.scalar(select(Tenant).where(Tenant.id.notin_(["devleaps", "acme"]))) is None


def test_an_unmapped_directory_joins_by_invite_and_comes_back_through_its_membership(
    client: TestClient, world: None, db: Session
) -> None:
    person = contoso(groups=["grp-platform-owners"])
    response = accept(client, person, invite(client, ACME_OWNER, "dev@contoso.example"))
    assert response.status_code == 200, response.text
    assert response.json()["tenant"] == "acme"
    # Next time, without naming a tenant: the account's one membership.
    answer = me(client, person).json()
    assert answer["tenant"] == "acme" and answer["operator"] is False
    # Contoso's groups never map roles in acme (grp-platform-owners is acme's platform owners group): only the
    # invite's role.
    assert roles(client, person) == {("team-data", "team_lead")}
    assert set(users_of(db, "dev@contoso.example")) == {"acme"}
    # The directory stays unassigned: only operators assign directories.
    acme = db.get(Tenant, "acme")
    assert acme is not None and acme.platform_settings["entra_tenant_ids"] == [ACME_ENTRA_TENANT]


def test_several_memberships_enter_the_first_active_one_and_switch_by_header(
    client: TestClient, world: None, db: Session
) -> None:
    person = contoso()
    assert accept(client, person, invite(client, ACME_OWNER, "dev@contoso.example")).status_code == 200
    devleaps_invite = invite(client, OWNER, "dev@contoso.example", role="developer", node="team-platform")
    assert accept(client, person, devleaps_invite).status_code == 200
    assert me(client, person).json()["tenant"] == "acme"
    assert me(client, person, tenant="devleaps").json()["tenant"] == "devleaps"
    db.execute(update(Tenant).where(Tenant.id == "acme").values(status="suspended"))
    db.commit()
    assert me(client, person).json()["tenant"] == "devleaps"


def test_a_verified_domain_lets_an_unmapped_directory_join_only_with_xms_edov(
    client: TestClient, world: None, db: Session
) -> None:
    verified_domain(db, "acme", "contoso.example")
    for refused in (
        contoso(),
        contoso(edov=False),
        contoso(extra={"xms_edov": True, "email": "x@contoso.example"}),
    ):
        response = me(client, refused)
        assert response.status_code == 403 and NO_ORGANISATION in response.json()["detail"]
    assert users_of(db, "dev@contoso.example") == {}

    person = contoso(edov=True, groups=["grp-platform-owners"])
    assert me(client, person).json()["tenant"] == "acme"
    assert roles(client, person) == {("team-data", "developer")}
    assert identity_verified(db, CONTOSO, "oid-contoso-dev") is True


def test_a_requested_tenant_must_be_one_of_the_persons(client: TestClient, world: None) -> None:
    person = contoso()
    assert accept(client, person, invite(client, ACME_OWNER, "dev@contoso.example")).status_code == 200
    response = me(client, person, tenant="devleaps")
    assert response.status_code == 403
    assert "not a member of tenant devleaps" in response.json()["detail"]


def test_a_misconfigured_directory_claimed_twice_is_still_refused(
    client: TestClient, world: None, db: Session
) -> None:
    db.execute(
        update(Tenant)
        .where(Tenant.id == "devleaps")
        .values(platform_settings={"entra_tenant_ids": [ACME_ENTRA_TENANT]})
    )
    db.commit()
    response = me(client, entra_token("new@acme.example", tenant=ACME_ENTRA_TENANT))
    assert response.status_code == 403
    assert NO_ORGANISATION not in response.json()["detail"]


def test_multi_tenant_api_refuses_msa_and_spoofed_issuers(client: TestClient, world: None) -> None:
    msa = entra_token("someone@outlook.com", tenant=MSA_DIRECTORY)
    assert me(client, msa).status_code == 401
    spoof = contoso(issuer=f"https://login.microsoftonline.com/{ENTRA_TENANT}/v2.0")
    assert me(client, spoof).status_code == 401
    # The reverse: the home directory's issuer with Contoso's tid is no home sign-in either.
    home_spoof = entra_token(
        "consultant@example.com", tenant=CONTOSO, issuer=f"https://sts.windows.net/{ENTRA_TENANT}/"
    )
    assert me(client, home_spoof).status_code == 401


# --- groups, operators and bootstrap admins never cross directories -----------------------------------------


def test_a_mapped_directorys_groups_never_apply_in_another_tenant(client: TestClient, world: None) -> None:
    """acme's owner (grp-platform-owners in acme's directory) joins devleaps: devleaps maps the same group id
    to platform_owner, but in devleaps the person has only the invite's role."""
    devleaps_invite = invite(client, OWNER, "owner@acme.example", role="developer", node="team-platform")
    assert accept(client, ACME_OWNER, devleaps_invite).status_code == 200
    assert roles(client, ACME_OWNER, tenant="devleaps") == {("team-platform", "developer")}
    assert ("acme", "platform_owner") in roles(client, ACME_OWNER)


def test_operators_come_only_from_the_home_directory(
    client: TestClient, world: None, settings: Settings
) -> None:
    settings.operators = ["consultant@example.com"]
    home = entra_token("consultant@example.com", oid="oid-consultant")
    assert me(client, home).json()["operator"] is True
    assert client.get("/v1/operator/tenants", headers=auth(home)).status_code == 200

    # The same address from Contoso, a member of the home tenant through an invite.
    spoof = contoso("consultant@example.com", oid="oid-spoof")
    devleaps_invite = invite(client, OWNER, "consultant@example.com", role="developer", node="team-platform")
    assert accept(client, spoof, devleaps_invite).status_code == 200
    assert me(client, spoof).json()["tenant"] == "devleaps"
    assert me(client, spoof).json()["operator"] is False
    assert client.get("/v1/operator/tenants", headers=auth(spoof)).status_code == 403
    # And from acme's directory, which an operator assigned to acme (not the home tenant).
    acme_spoof = entra_token("consultant@example.com", tenant=ACME_ENTRA_TENANT, oid="oid-acme-consultant")
    assert me(client, acme_spoof).json()["operator"] is False
    assert me(client, acme_spoof, tenant="devleaps").status_code == 403


def test_bootstrap_admins_come_only_from_the_tenants_own_directories(
    client: TestClient, world: None, settings: Settings, db: Session
) -> None:
    settings.bootstrap_admins = ["dev@contoso.example"]  # the home tenant's fallback
    db.execute(
        update(Tenant)
        .where(Tenant.id == "acme")
        .values(
            platform_settings={
                "entra_tenant_ids": [ACME_ENTRA_TENANT],
                "bootstrap_admins": ["dev@contoso.example"],
            }
        )
    )
    db.commit()
    person = contoso(edov=True)
    assert (
        accept(
            client, person, invite(client, ACME_OWNER, "dev@contoso.example", role="developer")
        ).status_code
        == 200
    )
    devleaps_invite = invite(client, OWNER, "dev@contoso.example", role="developer", node="team-platform")
    assert accept(client, person, devleaps_invite).status_code == 200
    assert roles(client, person) == {("team-data", "developer")}
    assert roles(client, person, tenant="devleaps") == {("team-platform", "developer")}

    # Control: acme's own directory does name acme's bootstrap admins.
    acme_person = entra_token("dev@contoso.example", tenant=ACME_ENTRA_TENANT, oid="oid-acme-dev")
    assert ("acme", "platform_owner") in roles(client, acme_person)


# --- verified e-mail end to end ----------------------------------------------------------------------------


def test_a_mapped_directory_with_xms_edov_has_a_verified_email_that_accepts_invites(
    client: TestClient, world: None, db: Session
) -> None:
    invite(client, ACME_OWNER, "ann@acme.example", role="team_lead")
    invite(client, ACME_OWNER, "bob@acme.example", role="team_lead")
    ann = entra_token(
        "ann@acme.example",
        tenant=ACME_ENTRA_TENANT,
        oid="oid-ann",
        extra={"xms_edov": True, "email": "ann@acme.example"},
    )
    bob = entra_token("bob@acme.example", tenant=ACME_ENTRA_TENANT, oid="oid-bob")  # no xms_edov
    assert ("team-data", "team_lead") in roles(client, ann)
    assert ("team-data", "team_lead") not in roles(client, bob)
    assert identity_verified(db, ACME_ENTRA_TENANT, "oid-ann") is True
    assert identity_verified(db, ACME_ENTRA_TENANT, "oid-bob") is False


def test_an_unmapped_directory_with_xms_edov_but_no_verified_domain_stays_unverified(
    client: TestClient, world: None, db: Session
) -> None:
    person = contoso(edov=True)
    assert accept(client, person, invite(client, ACME_OWNER, "dev@contoso.example")).status_code == 200
    assert identity_verified(db, CONTOSO, "oid-contoso-dev") is False


# --- the device page ---------------------------------------------------------------------------------------


@dataclass
class FakeEntra:
    """Entra's authorize and token endpoints for the device page, signing in a Contoso person."""

    email: str = "dev@contoso.example"
    directory: str = CONTOSO
    groups: frozenset[str] = frozenset({"grp-platform-owners"})
    edov: bool = False
    seen: list[str] = field(default_factory=list)

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        self.seen.append(state)
        return f"https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize?state={state}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> EntraClaims:
        assert code == "the-code" and code_verifier and nonce
        return EntraClaims(
            subject="oid-contoso-dev",
            tenant_id=self.directory,
            email=self.email,
            name="Dev",
            groups=self.groups,
            email_domain_verified=self.edov,
        )


@pytest.fixture
def device_entra(app: FastAPI, world: None, settings: Settings) -> FakeEntra:
    settings.token_secret = SECRET
    fake = FakeEntra()
    app.dependency_overrides[get_code_exchanger] = lambda: fake
    return fake


def device_sign_in(client: TestClient, entra: FakeEntra) -> tuple[dict[str, Any], Any]:
    code = client.post("/v1/device/code", data={"device_name": "laptop"}).json()
    response = client.post("/device", data={"user_code": code["user_code"]}, follow_redirects=False)
    assert response.status_code == 303, response.text
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    return code, confirmed(
        client, client.get("/device/callback", params={"state": state, "code": "the-code"})
    )


def poll(client: TestClient, device_code: str) -> dict[str, Any]:
    result: dict[str, Any] = client.post(
        "/v1/device/token", data={"grant_type": DEVICE_GRANT, "device_code": device_code}
    ).json()
    return result


def test_the_device_page_refuses_an_unmapped_directory_without_a_tenant(
    client: TestClient, device_entra: FakeEntra, db: Session
) -> None:
    code, callback = device_sign_in(client, device_entra)
    assert callback.status_code == 403
    assert NO_ORGANISATION in callback.text
    assert poll(client, code["device_code"])["error"] == "authorization_pending"
    assert users_of(db, "dev@contoso.example") == {}


def test_the_device_page_enters_the_membership_of_an_unmapped_directory(
    client: TestClient, device_entra: FakeEntra, db: Session
) -> None:
    person = contoso(groups=["grp-platform-owners"])
    assert (
        accept(
            client, person, invite(client, ACME_OWNER, "dev@contoso.example", role="developer")
        ).status_code
        == 200
    )
    code, callback = device_sign_in(client, device_entra)
    assert callback.status_code == 200, callback.text
    assert "Device connected" in callback.text
    tokens = poll(client, code["device_code"])
    assert tokens["tenant"] == "acme"
    assert roles(client, tokens["access_token"]) == {("team-data", "developer")}  # no groups from Contoso
    assert db.scalar(select(DeviceAuthorization.tenant_id)) == "acme"


def test_the_device_page_offers_a_choice_for_several_memberships(
    client: TestClient, device_entra: FakeEntra
) -> None:
    person = contoso()
    assert accept(client, person, invite(client, ACME_OWNER, "dev@contoso.example")).status_code == 200
    devleaps_invite = invite(client, OWNER, "dev@contoso.example", role="developer", node="team-platform")
    assert accept(client, person, devleaps_invite).status_code == 200
    code, callback = device_sign_in(client, device_entra)
    assert callback.status_code == 200 and "Choose an organisation" in callback.text
    # Only the offered tenants can be chosen.
    assert client.post("/v1/auth/choose", data={"tenant": "other"}).status_code == 403
    code, callback = device_sign_in(client, device_entra)
    chosen = confirmed(client, client.post("/v1/auth/choose", data={"tenant": "devleaps"}))
    assert chosen.status_code == 200 and "Device connected" in chosen.text
    assert poll(client, code["device_code"])["tenant"] == "devleaps"


def test_the_device_page_joins_by_verified_domain_with_xms_edov(
    client: TestClient, device_entra: FakeEntra, db: Session
) -> None:
    verified_domain(db, "acme", "contoso.example")
    code, callback = device_sign_in(client, device_entra)
    assert callback.status_code == 403  # no xms_edov: the address is not verified
    device_entra.edov = True
    code, callback = device_sign_in(client, device_entra)
    assert callback.status_code == 200, callback.text
    tokens = poll(client, code["device_code"])
    assert tokens["tenant"] == "acme"
    assert roles(client, tokens["access_token"]) == {("team-data", "developer")}


def test_the_device_page_keeps_the_mapped_directory_path(
    client: TestClient, device_entra: FakeEntra, db: Session
) -> None:
    device_entra.directory, device_entra.email = ACME_ENTRA_TENANT, "owner@acme.example"
    code, callback = device_sign_in(client, device_entra)
    assert callback.status_code == 200, callback.text
    tokens = poll(client, code["device_code"])
    assert tokens["tenant"] == "acme"


def test_the_entra_choice_cookie_is_refused_without_entra(
    client: TestClient, device_entra: FakeEntra, app: FastAPI
) -> None:
    person = contoso()
    assert accept(client, person, invite(client, ACME_OWNER, "dev@contoso.example")).status_code == 200
    devleaps_invite = invite(client, OWNER, "dev@contoso.example", role="developer", node="team-platform")
    assert accept(client, person, devleaps_invite).status_code == 200
    _, callback = device_sign_in(client, device_entra)
    assert "Choose an organisation" in callback.text
    app.dependency_overrides[get_code_exchanger] = lambda: None  # Entra turned off meanwhile
    response = confirmed(client, client.post("/v1/auth/choose", data={"tenant": "devleaps"}))
    assert response.status_code == 400 and "could not be matched" in response.text


def test_verifier_keys_default_to_the_directory_or_common_endpoint() -> None:
    assert EntraVerifier(ENTRA_TENANT, [AUDIENCE], keys=FakeKeys()).jwks_url.endswith(
        f"{ENTRA_TENANT}/discovery/v2.0/keys"
    )
    assert EntraVerifier(ENTRA_TENANT, [AUDIENCE], keys=FakeKeys(), multi_tenant=True).jwks_url == COMMON_KEYS
