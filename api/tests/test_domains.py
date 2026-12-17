"""Verified domains and joining a tenant by e-mail domain (TEMPA-065).

DNS is never queried: the routes get a fake lookup (`txt_lookup` override), the dnspython adapter is tested
against a patched resolver. The fixture tree and tokens are the ones of tests/test_memberships.py.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import dns.exception
import dns.resolver
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, JoinRequest, Tenant, TenantDomain
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.domains import txt_lookup
from tempa_api.services import domains
from tempa_api.services.domains import (
    RECHECKER,
    DnsFailure,
    DnsMissing,
    DnsPythonLookup,
    DomainError,
    check_txt,
    normalise_domain,
    recheck_due,
)
from tests import test_memberships
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, DirectoriesVerifier, auth, entra_token
from tests.conftest import publish_config
from tests.test_mcp_server import call as mcp
from tests.test_memberships import (
    DEV,
    LEAD,
    NL_ADMIN,
    OWNER,
    invite,
    login,
    me,
    roles_of,
    signed_in,
)
from tests.test_tenant_isolation import acme_config

people = test_memberships.people
"""Everyone of the fixture has signed in once (the fixture of tests/test_memberships.py)."""

DOMAIN = "acme-corp.com"
RECORD = f"_tempa-verification.{DOMAIN}"


class FakeDns:
    """TXT records by name; a name without one is NXDOMAIN, an exception is raised as is."""

    def __init__(self) -> None:
        self.records: dict[str, list[str] | Exception] = {}
        self.asked: list[str] = []

    def txt(self, name: str) -> list[str]:
        self.asked.append(name)
        value = self.records.get(name)
        if value is None:
            raise DnsMissing(name)
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture
def fake_dns(app: FastAPI) -> FakeDns:
    fake = FakeDns()
    app.dependency_overrides[txt_lookup] = lambda: fake
    return fake


def add(client: TestClient, token: str = OWNER, domain: str = DOMAIN) -> Any:
    return client.post("/v1/tenant/domains", json={"domain": domain}, headers=auth(token))


def verify(client: TestClient, token: str = OWNER, domain: str = DOMAIN) -> Any:
    return client.post(f"/v1/tenant/domains/{domain}/verify", headers=auth(token))


def policy(client: TestClient, token: str = OWNER, domain: str = DOMAIN, **body: Any) -> Any:
    return client.patch(f"/v1/tenant/domains/{domain}", json=body, headers=auth(token))


def publish(fake: FakeDns, response: Any) -> None:
    """Put the record the answer asks for into the fake DNS."""
    record = response.json()["domain"]["record"]
    fake.records[record["name"]] = ["v=spf1 -all", record["value"]]


def verified(client: TestClient, fake: FakeDns, token: str = OWNER, domain: str = DOMAIN) -> None:
    added = add(client, token, domain)
    assert added.status_code == 201, added.text
    publish(fake, added)
    checked = verify(client, token, domain)
    assert checked.status_code == 200 and checked.json()["check"]["result"] == "match", checked.text


def audit_actions(db: Session, prefix: str, tenant: str = "devleaps") -> list[AuditLog]:
    db.expire_all()
    return list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.tenant_id == tenant, AuditLog.action.startswith(prefix))
            .order_by(AuditLog.id)
        )
    )


def domain_row(db: Session, tenant: str = "devleaps", domain: str = DOMAIN) -> TenantDomain:
    db.expire_all()
    row = db.scalar(
        select(TenantDomain).where(TenantDomain.tenant_id == tenant, TenantDomain.domain == domain)
    )
    assert row is not None
    return row


# --- domain names, without a database -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("acme.com", "acme.com"),
        (" Acme.COM. ", "acme.com"),
        ("@acme.com", "acme.com"),
        ("mail.acme.co.uk", "mail.acme.co.uk"),
        ("bücher.de", "xn--bcher-kva.de"),
    ],
)
def test_domain_names_are_normalised(given: str, stored: str) -> None:
    assert normalise_domain(given) == stored


@pytest.mark.parametrize(
    "given", ["acme", "", "a@acme.com", "https://acme.com", "acme.com/x", "-acme.com", "acme..com", "1.2.3.4"]
)
def test_what_is_not_a_domain_is_refused(given: str) -> None:
    with pytest.raises(DomainError, match="not a domain name"):
        normalise_domain(given)


@pytest.mark.parametrize(
    "given", ["gmail.com", "Outlook.com", "hotmail.com", "icloud.com", "yahoo.com", "proton.me"]
)
def test_public_mail_domains_are_refused(given: str) -> None:
    with pytest.raises(DomainError, match="public mail domain"):
        normalise_domain(given)


def test_email_domains() -> None:
    assert domains.email_domain("Ann@Acme-Corp.com") == "acme-corp.com"
    assert domains.email_domain("ann@bücher.de") == "xn--bcher-kva.de"
    assert domains.email_domain("no-at-sign") is None


# --- the TXT check ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("record", "result"),
    [
        (["v=spf1 -all", "tempa-verification=abc123"], "match"),
        ([" tempa-verification=abc123 "], "match"),
        (["tempa-verification=other"], "mismatch"),
        ([], "mismatch"),
        (None, "missing"),
        (DnsFailure("no answer within 5s"), "error"),
    ],
    ids=["match", "match-trimmed", "mismatch", "empty", "missing", "timeout"],
)
def test_the_txt_check(record: list[str] | Exception | None, result: str) -> None:
    fake = FakeDns()
    if record is not None:
        fake.records["_tempa-verification.acme.com"] = record
    check = check_txt(fake, "acme.com", "abc123")
    assert check.result == result
    assert fake.asked == ["_tempa-verification.acme.com"]
    assert check.found is (result == "match")
    assert check.definite is (result in ("mismatch", "missing"))


class FakeRecord:
    def __init__(self, *strings: bytes) -> None:
        self.strings = strings


def resolver_that(outcome: Callable[[], Any]) -> Callable[..., Any]:
    def resolve(self: dns.resolver.Resolver, name: str, rdtype: str, search: bool = True) -> Any:
        assert (name, rdtype, search) == ("_tempa-verification.acme.com", "TXT", False)
        assert self.lifetime == 3.0
        return outcome()

    return resolve


def _raise(kind: type[Exception]) -> Callable[[], Any]:
    def go() -> Any:
        raise kind()

    return go


@pytest.mark.parametrize(
    ("outcome", "result"),
    [
        (lambda: [FakeRecord(b"tempa-verification=", b"abc123")], "match"),  # a split long record
        (lambda: [FakeRecord(b"something else")], "mismatch"),
        (_raise(dns.resolver.NXDOMAIN), "missing"),
        (_raise(dns.resolver.NoAnswer), "missing"),
        (_raise(dns.exception.Timeout), "error"),
        (_raise(dns.resolver.NoNameservers), "error"),
        (_raise(dns.exception.DNSException), "error"),
    ],
    ids=["match", "mismatch", "nxdomain", "no-answer", "timeout", "servfail", "other"],
)
def test_the_dnspython_lookup(
    monkeypatch: pytest.MonkeyPatch, outcome: Callable[[], Any], result: str
) -> None:
    monkeypatch.setattr(dns.resolver.Resolver, "resolve", resolver_that(outcome))
    lookup = DnsPythonLookup(3.0, ["192.0.2.53"])
    assert lookup.resolver().nameservers == ["192.0.2.53"]
    assert check_txt(lookup, "acme.com", "abc123").result == result


# --- claiming and verifying through the API ----------------------------------------------------------------


def test_claim_and_verify(
    client: TestClient,
    people: dict[str, uuid.UUID],
    fake_dns: FakeDns,
    db: Session,
) -> None:
    added = add(client, domain="Acme-Corp.COM")
    assert added.status_code == 201, added.text
    body = added.json()["domain"]
    assert (body["domain"], body["status"], body["join_policy"], body["default_node"]) == (
        DOMAIN,
        "pending",
        "off",
        None,
    )
    record = body["record"]
    assert record["type"] == "TXT" and record["name"] == RECORD
    assert record["value"].startswith("tempa-verification=") and len(record["value"]) > 40

    missing = verify(client)
    assert missing.status_code == 200
    assert missing.json()["check"]["result"] == "missing"
    assert missing.json()["domain"]["status"] == "pending"
    assert RECORD in missing.json()["domain"]["check_error"]

    fake_dns.records[RECORD] = ["tempa-verification=someone-elses"]
    assert verify(client).json()["check"]["result"] == "mismatch"
    fake_dns.records[RECORD] = DnsFailure("no answer within 5s")
    timed_out = verify(client).json()
    assert (timed_out["check"]["result"], timed_out["domain"]["status"]) == ("error", "pending")

    publish(fake_dns, added)
    ok = verify(client).json()
    assert (ok["check"]["result"], ok["domain"]["status"]) == ("match", "verified")
    assert ok["domain"]["verified_at"] and ok["domain"]["check_error"] is None
    assert [e.action for e in audit_actions(db, "domain.")] == ["domain.add", "domain.verify"]

    listed = client.get("/v1/tenant/domains", headers=auth(OWNER)).json()
    assert [d["domain"] for d in listed["domains"]] == [DOMAIN]
    assert listed["recheck_hours"] == 24


def test_claims_are_refused_when_taken_public_or_repeated(
    client: TestClient,
    people: dict[str, uuid.UUID],
    fake_dns: FakeDns,
) -> None:
    assert add(client).status_code == 201
    again = add(client, domain=f"{DOMAIN}.")
    assert again.status_code == 409 and "already" in again.json()["detail"]
    public = add(client, domain="gmail.com")
    assert public.status_code == 422 and "public mail domain" in public.json()["detail"]
    assert add(client, domain="not a domain").status_code == 422


@pytest.mark.parametrize(("token", "status"), [(NL_ADMIN, 403), (LEAD, 403), (DEV, 403), (OWNER, 200)])
def test_only_platform_owners_manage_domains(
    client: TestClient,
    people: dict[str, uuid.UUID],
    fake_dns: FakeDns,
    token: str,
    status: int,
) -> None:
    assert add(client).status_code == 201
    assert client.get("/v1/tenant/domains", headers=auth(token)).status_code == status
    assert verify(client, token).status_code == status
    assert policy(client, token, join_policy="off").status_code == status
    assert add(client, token, "other-corp.com").status_code == (201 if status == 200 else 403)
    removed = client.delete(f"/v1/tenant/domains/{DOMAIN}", headers=auth(token))
    assert removed.status_code == status


def test_the_join_policy_needs_a_node(
    client: TestClient,
    people: dict[str, uuid.UUID],
    fake_dns: FakeDns,
    db: Session,
) -> None:
    verified(client, fake_dns)
    refused = policy(client, join_policy="join")
    assert refused.status_code == 422 and "default_node" in refused.json()["detail"]
    assert policy(client, join_policy="join", default_node="nope").status_code == 422
    assert policy(client, join_policy="sometimes").status_code == 422
    changed = policy(client, join_policy="approval", default_node="team-data")
    assert changed.status_code == 200
    assert (changed.json()["domain"]["join_policy"], changed.json()["domain"]["default_node"]) == (
        "approval",
        "team-data",
    )
    assert policy(client, default_node=None).status_code == 422  # still approval
    assert policy(client, join_policy="off", default_node=None).json()["domain"]["default_node"] is None
    assert policy(client, join_policy="off").status_code == 200  # no change, not audited
    [first, second] = audit_actions(db, "domain.policy_change")
    assert first.details == {"join_policy": "approval", "default_node": "team-data"}
    assert second.details == {"join_policy": "off", "default_node": None}


def test_unknown_domains_answer_404(
    client: TestClient,
    people: dict[str, uuid.UUID],
    fake_dns: FakeDns,
) -> None:
    assert verify(client, domain="nobody.com").status_code == 404
    assert policy(client, domain="nobody.com", join_policy="off").status_code == 404
    assert client.delete("/v1/tenant/domains/nobody.com", headers=auth(OWNER)).status_code == 404
    assert client.delete("/v1/tenant/domains/x@y", headers=auth(OWNER)).status_code == 404


# --- two tenants ------------------------------------------------------------------------------------------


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


def test_a_domain_is_verified_by_one_tenant_only(
    client: TestClient,
    people: dict[str, uuid.UUID],
    acme: str,
    fake_dns: FakeDns,
    db: Session,
) -> None:
    # Both may claim it while nobody has verified it; each gets its own token.
    devleaps_claim = add(client)
    acme_claim = add(client, acme)
    assert acme_claim.status_code == 201
    assert (
        devleaps_claim.json()["domain"]["record"]["value"] != acme_claim.json()["domain"]["record"]["value"]
    )
    publish(fake_dns, devleaps_claim)
    assert verify(client).json()["domain"]["status"] == "verified"

    # acme publishes its own value too: still 409, the domain is devleaps'.
    fake_dns.records[RECORD] = [acme_claim.json()["domain"]["record"]["value"]]
    taken = verify(client, acme)
    assert taken.status_code == 409 and "another Tempa tenant" in taken.json()["detail"]
    assert domain_row(db, "acme").status == "pending"
    # A new claim is refused outright, and says nothing about who holds it.
    assert add(client, acme, "other-corp.com").status_code == 201
    claim = client.post("/v1/tenant/domains", json={"domain": DOMAIN}, headers=auth(acme))
    assert claim.status_code == 409  # acme has it pending already
    client.delete(f"/v1/tenant/domains/{DOMAIN}", headers=auth(acme))
    refused = add(client, acme)
    assert refused.status_code == 409 and "devleaps" not in refused.text

    # The database holds the line too, whatever the code does (a race between two verifications).
    row = domain_row(db, "acme", "other-corp.com")
    db.execute(update(TenantDomain).where(TenantDomain.id == row.id).values(domain=DOMAIN))
    db.commit()
    with pytest.raises(IntegrityError, match="uq_tenant_domains_verified"):
        db.execute(update(TenantDomain).where(TenantDomain.id == row.id).values(status="verified"))
    db.rollback()

    # Once devleaps removes it, acme can verify it.
    assert client.delete(f"/v1/tenant/domains/{DOMAIN}", headers=auth(OWNER)).status_code == 200
    db.execute(update(TenantDomain).where(TenantDomain.id == row.id).values(token="acme-token"))
    db.commit()
    fake_dns.records[RECORD] = ["tempa-verification=acme-token"]
    assert verify(client, acme).json()["domain"]["status"] == "verified"


def test_tenants_never_see_each_others_domains_or_requests(
    client: TestClient,
    people: dict[str, uuid.UUID],
    acme: str,
    fake_dns: FakeDns,
    owner_engine: Engine,
    db: Session,
) -> None:
    verified(client, fake_dns)
    policy(client, join_policy="approval", default_node="team-data")
    signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True))
    request_id = client.get("/v1/join-requests", headers=auth(OWNER)).json()["join_requests"][0]["id"]

    assert client.get("/v1/tenant/domains", headers=auth(acme)).json()["domains"] == []
    assert verify(client, acme).status_code == 404
    assert policy(client, acme, join_policy="off").status_code == 404
    assert client.delete(f"/v1/tenant/domains/{DOMAIN}", headers=auth(acme)).status_code == 404
    assert client.get("/v1/join-requests", headers=auth(acme)).json()["join_requests"] == []
    assert client.post(f"/v1/join-requests/{request_id}/approve", headers=auth(acme)).status_code == 404
    # A verified sign-in to acme with the address joins nothing: the domain is devleaps'.
    assert signed_in(owner_engine, login(f"bob@{DOMAIN}", verified=True), tenant="acme") == set()

    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        assert session.scalars(select(TenantDomain)).all() == []
        assert session.scalars(select(JoinRequest)).all() == []
    with Session(owner_engine) as session:
        bind_tenant(session, "devleaps")
        assert len(session.scalars(select(TenantDomain)).all()) == 1
        assert len(session.scalars(select(JoinRequest)).all()) == 1


# --- joining at sign-in -----------------------------------------------------------------------------------


@pytest.fixture
def joinable(client: TestClient, people: dict[str, uuid.UUID], fake_dns: FakeDns) -> None:
    verified(client, fake_dns)
    assert policy(client, join_policy="join", default_node="team-data").status_code == 200


def test_a_verified_email_joins_as_developer(
    client: TestClient, joinable: None, owner_engine: Engine, db: Session
) -> None:
    assert signed_in(owner_engine, login(f"Ann@{DOMAIN.upper()}", verified=True)) == {
        ("team-data", "developer/manual")
    }
    [joined] = audit_actions(db, "member.domain_join")
    assert (joined.actor, joined.target, joined.node_path) == (
        f"ann@{DOMAIN}",
        f"ann@{DOMAIN}",
        "devleaps.opco_nl.team_data",
    )
    assert joined.details["domain"] == DOMAIN and joined.details["role"] == "developer"
    [granted] = audit_actions(db, "member.grant")
    assert granted.details | {"node": None} == {
        "role": "developer",
        "source": "manual",
        "domain": DOMAIN,
        "node": None,
    }
    row = db.scalar(select(JoinRequest))
    assert row is not None and row.status == "joined"
    # Once: the next sign-in changes nothing.
    assert signed_in(owner_engine, login(f"Ann@{DOMAIN.upper()}", verified=True)) == {
        ("team-data", "developer/manual")
    }
    assert len(audit_actions(db, "member.domain_join")) == 1


def test_a_revoked_join_is_not_redone(
    client: TestClient, joinable: None, owner_engine: Engine, db: Session
) -> None:
    signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True))
    row = db.scalar(select(JoinRequest))
    assert row is not None
    revoked = client.delete(f"/v1/nodes/team-data/members/{row.user_id}/roles/developer", headers=auth(OWNER))
    assert revoked.status_code == 200
    assert signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True)) == set()


@pytest.mark.parametrize("case", ["unverified", "other-domain", "subdomain", "entra"], ids=lambda c: str(c))
def test_joining_needs_a_provider_verified_email_at_the_domain(
    client: TestClient, joinable: None, owner_engine: Engine, db: Session, case: str
) -> None:
    if case == "entra":
        # Entra e-mails are never verified (TEMPA-060): a directory login with the address joins nothing.
        assert roles_of(client, entra_token(f"ann@{DOMAIN}")) == set()
    else:
        email = {
            "unverified": f"ann@{DOMAIN}",
            "other-domain": "ann@elsewhere.com",
            "subdomain": f"ann@eu.{DOMAIN}",
        }[case]
        assert signed_in(owner_engine, login(email, verified=case != "unverified")) == set()
    assert db.scalar(select(JoinRequest)) is None
    assert audit_actions(db, "member.domain_join") == []


def test_a_changed_address_never_joins(
    client: TestClient, joinable: None, owner_engine: Engine, db: Session
) -> None:
    """An identity whose e-mail changes is stored unverified (TEMPA-060): no join on the new address."""
    assert signed_in(owner_engine, login("mine@elsewhere.com", verified=True, subject="s1")) == set()
    assert signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True, subject="s1")) == set()


@pytest.mark.parametrize("state", ["pending", "lapsed", "off", "no-node"])
def test_no_join_through_an_unverified_domain_or_with_joining_off(
    client: TestClient, joinable: None, owner_engine: Engine, db: Session, state: str
) -> None:
    changes: dict[str, dict[str, Any]] = {
        "pending": {"status": "pending"},
        "lapsed": {"status": "lapsed"},
        "off": {"join_policy": "off"},
        "no-node": {"default_node_id": None},
    }
    db.execute(update(TenantDomain).values(**changes[state]))
    db.commit()
    assert signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True)) == set()


def test_someone_with_a_role_already_does_not_join(
    client: TestClient, joinable: None, owner_engine: Engine, db: Session
) -> None:
    """An invite accepted at the same sign-in wins: the person keeps the invite's role only."""
    invite(client, OWNER, "opco-sr", "auditor", email=f"ann@{DOMAIN}")
    assert signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True)) == {("opco-sr", "auditor/manual")}
    assert db.scalar(select(JoinRequest)) is None


# --- join requests ----------------------------------------------------------------------------------------


@pytest.fixture
def requested(
    client: TestClient,
    people: dict[str, uuid.UUID],
    fake_dns: FakeDns,
    owner_engine: Engine,
) -> list[str]:
    """Two pending join requests to team-data (inside opco-nl)."""
    verified(client, fake_dns)
    assert policy(client, join_policy="approval", default_node="team-data").status_code == 200
    for name in ("ann", "bob"):
        assert signed_in(owner_engine, login(f"{name}@{DOMAIN}", verified=True)) == set()
    listed = client.get("/v1/join-requests", headers=auth(NL_ADMIN)).json()["join_requests"]
    assert [(r["email"], r["node"], r["role"], r["domain"], r["status"]) for r in listed] == [
        (f"ann@{DOMAIN}", "team-data", "developer", DOMAIN, "pending"),
        (f"bob@{DOMAIN}", "team-data", "developer", DOMAIN, "pending"),
    ]
    return [r["id"] for r in listed]


def test_approval_flow(client: TestClient, requested: list[str], owner_engine: Engine, db: Session) -> None:
    ann, bob = requested
    assert [e.details["domain"] for e in audit_actions(db, "member.join_request")] == [DOMAIN, DOMAIN]

    approved = client.post(f"/v1/join-requests/{ann}/approve", headers=auth(NL_ADMIN))
    assert approved.status_code == 200 and approved.json()["join_request"]["status"] == "approved"
    assert signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True)) == {
        ("team-data", "developer/manual")
    }
    denied = client.post(f"/v1/join-requests/{bob}/deny", headers=auth(OWNER))
    assert denied.status_code == 200 and denied.json()["join_request"]["decided_by"] == "owner@example.com"
    # A denied person is not asked about again; an invite still works for them.
    assert signed_in(owner_engine, login(f"bob@{DOMAIN}", verified=True)) == set()
    assert client.get("/v1/join-requests", headers=auth(OWNER)).json()["join_requests"] == []

    again = client.post(f"/v1/join-requests/{ann}/deny", headers=auth(OWNER))
    assert again.status_code == 409 and "already approved" in again.json()["detail"]
    assert client.post(f"/v1/join-requests/{uuid.uuid4()}/approve", headers=auth(OWNER)).status_code == 404
    assert [(e.action, e.actor) for e in audit_actions(db, "member.join_")][-2:] == [
        ("member.join_approve", "nl@example.com"),
        ("member.join_deny", "owner@example.com"),
    ]
    [grant_entry] = [e for e in audit_actions(db, "member.grant") if e.target == f"ann@{DOMAIN}"]
    assert grant_entry.actor == "nl@example.com" and grant_entry.details["join_request"] == ann


@pytest.mark.parametrize(("token", "listed", "status"), [(LEAD, 403, 403), (DEV, 403, 403)])
def test_only_member_writers_decide_join_requests(
    client: TestClient, requested: list[str], token: str, listed: int, status: int
) -> None:
    assert client.get("/v1/join-requests", headers=auth(token)).status_code == listed
    assert client.post(f"/v1/join-requests/{requested[0]}/approve", headers=auth(token)).status_code == status
    assert client.post(f"/v1/join-requests/{requested[0]}/deny", headers=auth(token)).status_code == status


def test_a_node_admin_sees_only_requests_in_their_subtree(
    client: TestClient, requested: list[str], db: Session
) -> None:
    assert policy(client, default_node="opco-sr").status_code == 200
    db.execute(update(JoinRequest).values(node_id=domain_row(db).default_node_id))
    db.commit()
    assert client.get("/v1/join-requests", headers=auth(NL_ADMIN)).json()["join_requests"] == []
    refused = client.post(f"/v1/join-requests/{requested[0]}/approve", headers=auth(NL_ADMIN))
    assert refused.status_code == 403
    assert len(client.get("/v1/join-requests", headers=auth(OWNER)).json()["join_requests"]) == 2


# --- the periodic recheck ---------------------------------------------------------------------------------


def test_the_recheck_lapses_a_domain_whose_record_is_gone(
    client: TestClient,
    joinable: None,
    fake_dns: FakeDns,
    settings: Settings,
    db: Session,
    owner_engine: Engine,
) -> None:
    every = timedelta(hours=24)
    # Just verified: not due.
    assert recheck_due(settings, fake_dns, every) == {"checked": 0, "lapsed": 0}
    db.execute(update(TenantDomain).values(checked_at=datetime.now(UTC) - timedelta(hours=25)))
    db.commit()
    assert recheck_due(settings, fake_dns, every) == {"checked": 1, "lapsed": 0}
    assert domain_row(db).status == "verified"

    db.execute(update(TenantDomain).values(checked_at=datetime.now(UTC) - timedelta(hours=25)))
    db.commit()
    del fake_dns.records[RECORD]
    assert recheck_due(settings, fake_dns, every) == {"checked": 1, "lapsed": 1}
    row = domain_row(db)
    assert row.status == "lapsed" and RECORD in (row.check_error or "")
    [lapse] = audit_actions(db, "domain.lapse")
    assert lapse.actor == RECHECKER and lapse.details["result"] == "missing"
    # Joining stops at once; the domain is verified again by verify now.
    assert signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True)) == set()
    fake_dns.records[RECORD] = [f"tempa-verification={row.token}"]
    assert verify(client).json()["domain"]["status"] == "verified"


def test_a_failing_lookup_lapses_only_after_the_grace_period(
    client: TestClient, joinable: None, fake_dns: FakeDns, settings: Settings, db: Session
) -> None:
    every = timedelta(hours=24)
    fake_dns.records[RECORD] = DnsFailure("no answer within 5s")
    db.execute(update(TenantDomain).values(checked_at=datetime.now(UTC) - timedelta(days=2)))
    db.commit()
    assert recheck_due(settings, fake_dns, every) == {"checked": 1, "lapsed": 0}
    row = domain_row(db)
    assert row.status == "verified" and "failed" in (row.check_error or "")

    stale = datetime.now(UTC) - domains.ERROR_GRACE - timedelta(hours=1)
    db.execute(update(TenantDomain).values(checked_at=stale, verified_at=stale))
    db.commit()
    assert recheck_due(settings, fake_dns, every) == {"checked": 1, "lapsed": 1}


def test_verify_now_lapses_a_verified_domain_whose_record_is_gone(
    client: TestClient, joinable: None, fake_dns: FakeDns, db: Session
) -> None:
    fake_dns.records[RECORD] = DnsFailure("no answer within 5s")
    assert verify(client).json()["domain"]["status"] == "verified"  # no answer: nothing changes
    fake_dns.records[RECORD] = ["tempa-verification=gone"]
    lapsed = verify(client).json()
    assert (lapsed["check"]["result"], lapsed["domain"]["status"]) == ("mismatch", "lapsed")
    assert [e.actor for e in audit_actions(db, "domain.lapse")] == ["owner@example.com"]


def test_removing_a_domain_stops_joining_and_keeps_roles(
    client: TestClient, joinable: None, owner_engine: Engine, db: Session
) -> None:
    signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True))
    removed = client.delete(f"/v1/tenant/domains/{DOMAIN}", headers=auth(OWNER))
    assert removed.status_code == 200 and removed.json() == {"removed": DOMAIN}
    assert signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True)) == {
        ("team-data", "developer/manual")
    }
    assert signed_in(owner_engine, login(f"bob@{DOMAIN}", verified=True)) == set()
    assert [e.action for e in audit_actions(db, "domain.remove")] == ["domain.remove"]


# --- MCP --------------------------------------------------------------------------------------------------


def test_the_mcp_tools_do_what_the_ui_does_and_are_audited_as_mcp(
    client: TestClient,
    people: dict[str, uuid.UUID],
    fake_dns: FakeDns,
    owner_engine: Engine,
    db: Session,
) -> None:
    ok, added = mcp(client, OWNER, "add_domain", domain=DOMAIN)
    assert ok and added["domain"]["status"] == "pending"
    ok, text = mcp(client, NL_ADMIN, "add_domain", domain="other-corp.com")
    assert not ok and "403: " in text
    fake_dns.records[RECORD] = [added["domain"]["record"]["value"]]
    ok, checked = mcp(client, OWNER, "verify_domain", domain=DOMAIN)
    assert ok and checked["check"]["result"] == "match"
    ok, changed = mcp(
        client, OWNER, "set_domain_policy", domain=DOMAIN, join_policy="approval", default_node="team-data"
    )
    assert ok and changed["domain"]["join_policy"] == "approval"
    ok, listed = mcp(client, OWNER, "list_domains")
    assert ok and [d["status"] for d in listed["domains"]] == ["verified"]

    signed_in(owner_engine, login(f"ann@{DOMAIN}", verified=True))
    signed_in(owner_engine, login(f"bob@{DOMAIN}", verified=True))
    ok, requests = mcp(client, NL_ADMIN, "list_join_requests")
    assert ok and len(requests["join_requests"]) == 2
    ann, bob = (r["id"] for r in requests["join_requests"])
    assert mcp(client, NL_ADMIN, "approve_join_request", request_id=ann)[0]
    assert mcp(client, NL_ADMIN, "deny_join_request", request_id=bob)[0]
    ok, _ = mcp(client, OWNER, "remove_domain", domain=DOMAIN)
    assert ok
    channels = {(e.action, e.channel) for e in audit_actions(db, "domain.")} | {
        (e.action, e.channel) for e in audit_actions(db, "member.join_") if e.action != "member.join_request"
    }
    assert channels == {
        ("domain.add", "mcp"),
        ("domain.verify", "mcp"),
        ("domain.policy_change", "mcp"),
        ("domain.remove", "mcp"),
        ("member.join_approve", "mcp"),
        ("member.join_deny", "mcp"),
    }
