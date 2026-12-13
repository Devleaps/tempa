"""Accounts and identities (TEMPA-060): sign-in, no linking by e-mail (TEMPA-212), takeover cases and the
row-level security of the two global tables.

Every sign-in runs in its own session as the table owner, like a request: `sign_in` binds the tenant itself.
"""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from tempa_api.auth.entra import EntraClaims, entra_identity
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.db.models import Account, AuditLog, ConfigVersion, Identity, Member, Tenant, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.services.accounts import LinkRequired, SignIn, SignInConflict, sign_in
from tests.auth_helpers import ENTRA_TENANT, auth, entra_token

TENANTS = ("devleaps", "acme")


@pytest.fixture
def tenants(db: Session) -> None:
    for tenant in TENANTS:
        db.add(Tenant(id=tenant, name=tenant, settings={}))
    db.commit()


def login(
    provider: str, subject: str, email: str, *, verified: bool, name: str | None = None
) -> ProviderIdentity:
    return ProviderIdentity(
        provider=provider, subject=subject, email=email, email_verified=verified, name=name
    )


def signed_in(owner_engine: Engine, identity: ProviderIdentity, tenant: str = "devleaps") -> SignIn:
    """One sign-in, committed, in a fresh session (like a request)."""
    with Session(owner_engine, expire_on_commit=False) as session:
        result = sign_in(session, identity, tenant)
        session.commit()
        return result


def identities_of(db: Session, account_id: uuid.UUID) -> set[tuple[str, str, str | None, bool]]:
    db.expire_all()
    return {
        (i.provider, i.subject, i.email, i.email_verified)
        for i in db.scalars(select(Identity).where(Identity.account_id == account_id))
    }


def links(db: Session) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.action == "account.link").order_by(AuditLog.id)))


def count(db: Session, model: type[Account] | type[Identity] | type[User]) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


# --- the model ------------------------------------------------------------------------------------------


def test_a_new_login_creates_an_account_an_identity_and_a_membership(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    result = signed_in(owner_engine, login("google", "g-1", "Ann@Example.com", verified=True, name="Ann"))
    assert (result.user.tenant_id, result.user.account_id) == ("devleaps", result.account.id)
    assert (result.account.email, result.account.name) == ("ann@example.com", "Ann")
    assert identities_of(db, result.account.id) == {("google", "g-1", "ann@example.com", True)}
    user = db.get(User, result.user.id)
    assert user is not None and (user.email, user.name, user.subject) == (
        "ann@example.com",
        "Ann",
        "google:g-1",
    )
    identity = db.scalar(select(Identity).where(Identity.subject == "g-1"))
    assert identity is not None and identity.last_login_at is not None


def test_the_same_login_finds_the_same_account_and_membership(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    first = signed_in(owner_engine, login("google", "g-1", "ann@example.com", verified=True))
    again = signed_in(owner_engine, login("google", "g-1", "ann@example.com", verified=True, name="Ann B"))
    assert (again.user.id, again.account.id) == (first.user.id, first.account.id)
    assert (count(db, Account), count(db, Identity), count(db, User)) == (1, 1, 1)
    assert again.user.name == "Ann B"


def test_one_account_has_a_membership_per_tenant(owner_engine: Engine, db: Session, tenants: None) -> None:
    """A consultant working for two clients: one account, one user per tenant (TEMPA-066 builds on this)."""
    identity = login("google", "g-1", "ann@example.com", verified=True)
    devleaps = signed_in(owner_engine, identity, "devleaps")
    acme = signed_in(owner_engine, identity, "acme")
    assert devleaps.account.id == acme.account.id
    assert devleaps.user.id != acme.user.id
    assert {(u.tenant_id, u.account_id) for u in db.scalars(select(User))} == {
        ("devleaps", devleaps.account.id),
        ("acme", devleaps.account.id),
    }


def test_the_entra_identity_is_the_oid_within_its_directory_and_never_verified() -> None:
    claims = EntraClaims(
        subject="oid-1", tenant_id="ABCD-Dir", email="ann@example.com", name="Ann", groups=frozenset()
    )
    assert entra_identity(claims) == ProviderIdentity(
        provider="entra",
        subject="abcd-dir/oid-1",
        email="ann@example.com",
        email_verified=False,
        name="Ann",
        user_subject="oid-1",
    )


# --- no linking by e-mail at sign-in (TEMPA-212) ---------------------------------------------------------


def test_a_new_login_with_the_verified_email_of_an_account_is_refused(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    """Before TEMPA-212 this linked the GitHub login into the Google account: now it is added only from a
    signed-in session (`tests/test_add_login.py`)."""
    google = signed_in(owner_engine, login("google", "g-1", "ann@example.com", verified=True))
    with pytest.raises(LinkRequired, match="belongs to an existing Tempa account"):
        signed_in(owner_engine, login("github", "42", "ANN@example.com", verified=True))
    assert identities_of(db, google.account.id) == {("google", "g-1", "ann@example.com", True)}
    assert count(db, Account) == 1 and count(db, Identity) == 1
    assert links(db) == []


def test_an_unverified_email_never_links(owner_engine: Engine, db: Session, tenants: None) -> None:
    google = signed_in(owner_engine, login("google", "g-1", "ann@example.com", verified=True))
    github = signed_in(owner_engine, login("github", "42", "ann@example.com", verified=False))
    assert github.account.id != google.account.id
    assert identities_of(db, google.account.id) == {("google", "g-1", "ann@example.com", True)}
    assert links(db) == []


def test_a_verified_email_never_links_to_an_unverified_one(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    """An Entra login's e-mail is not verified: a Google login with that address gets its own account."""
    entra = signed_in(owner_engine, login("entra", "dir/oid-1", "ann@example.com", verified=False))
    google = signed_in(owner_engine, login("google", "g-1", "ann@example.com", verified=True), "acme")
    assert google.account.id != entra.account.id
    assert links(db) == []


def test_an_email_verified_on_several_accounts_is_refused_too(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    for subject in ("a", "b"):
        account = Account(email="ann@example.com")
        db.add(account)
        db.flush()
        db.add(
            Identity(
                account_id=account.id,
                provider="google",
                subject=subject,
                email="ann@example.com",
                email_verified=True,
            )
        )
    db.commit()
    with pytest.raises(LinkRequired):
        signed_in(owner_engine, login("github", "42", "ann@example.com", verified=True))
    assert count(db, Account) == 2


def test_a_changed_email_never_moves_an_identity_to_another_account(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    """Mallory changes the address of her own login to the victim's: she stays in her own account."""
    victim = signed_in(owner_engine, login("google", "v-1", "victim@corp.example", verified=True))
    mallory = signed_in(owner_engine, login("github", "m-1", "mallory@evil.example", verified=True))
    for _ in range(2):  # signing in again with the same address does not make it verified either
        again = signed_in(owner_engine, login("github", "m-1", "victim@corp.example", verified=True))
        assert (again.account.id, again.user.id) == (mallory.account.id, mallory.user.id)
    assert identities_of(db, mallory.account.id) == {("github", "m-1", "victim@corp.example", False)}
    assert identities_of(db, victim.account.id) == {("google", "v-1", "victim@corp.example", True)}


def test_a_changed_email_cannot_pre_hijack_a_future_account(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    """Mallory claims the address before the victim ever signs in: the victim still gets their own account."""
    mallory = signed_in(owner_engine, login("github", "m-1", "mallory@evil.example", verified=True))
    signed_in(owner_engine, login("github", "m-1", "victim@corp.example", verified=True))
    victim = signed_in(owner_engine, login("google", "v-1", "victim@corp.example", verified=True))
    assert victim.account.id != mallory.account.id
    assert links(db) == []


# --- memberships from before accounts -------------------------------------------------------------------


def legacy_user(db: Session, subject: str, account_id: uuid.UUID | None = None) -> User:
    user = User(tenant_id="devleaps", subject=subject, email="ann@example.com", account_id=account_id)
    db.add(user)
    db.commit()
    return user


def test_a_user_without_an_account_is_adopted_at_its_next_sign_in(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    """A user the previous release created during a rolling deploy (no account): same user, now linked."""
    old = legacy_user(db, "oid-1")
    claims = EntraClaims("oid-1", ENTRA_TENANT, "ann@example.com", "Ann", frozenset())
    result = signed_in(owner_engine, entra_identity(claims))
    assert result.user.id == old.id and result.user.account_id == result.account.id
    assert identities_of(db, result.account.id) == {
        ("entra", f"{ENTRA_TENANT}/oid-1", "ann@example.com", False)
    }
    assert count(db, User) == 1


def test_a_backfilled_account_without_identity_gets_the_identity(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    """Migration 0007 leaves the identity out when it cannot know the Entra directory: sign-in adds it."""
    account = Account(email="ann@example.com")
    db.add(account)
    db.flush()
    old = legacy_user(db, "oid-1", account.id)
    claims = EntraClaims("oid-1", ENTRA_TENANT, "ann@example.com", "Ann", frozenset())
    result = signed_in(owner_engine, entra_identity(claims))
    assert (result.user.id, result.account.id) == (old.id, account.id)
    assert count(db, Account) == 1


def test_a_legacy_user_of_another_identity_is_never_taken_over(
    owner_engine: Engine, db: Session, tenants: None
) -> None:
    """The tenant's user with this oid belongs to an account that already has another Entra identity."""
    account = Account(email="ann@example.com")
    db.add(account)
    db.flush()
    db.add(Identity(account_id=account.id, provider="entra", subject="other-dir/oid-1", email_verified=False))
    legacy_user(db, "oid-1", account.id)
    claims = EntraClaims("oid-1", ENTRA_TENANT, "ann@example.com", "Ann", frozenset())
    with pytest.raises(SignInConflict):
        signed_in(owner_engine, entra_identity(claims))


# --- the Entra paths go through sign-in, unchanged ------------------------------------------------------


def test_an_entra_login_signs_in_through_the_account(
    client: TestClient, db: Session, published: ConfigVersion
) -> None:
    token = entra_token("nl@example.com", ["grp-nl-admins"], oid="oid-nl")
    first = client.get("/v1/me", headers=auth(token))
    assert first.status_code == 200, first.text
    again = client.get("/v1/me", headers=auth(token))
    assert again.json() == first.json()
    [user] = db.scalars(select(User)).all()
    assert user.subject == "oid-nl"  # the previous release finds the same user during a rolling deploy
    assert user.account_id is not None
    assert identities_of(db, user.account_id) == {
        ("entra", f"{ENTRA_TENANT}/oid-nl", "nl@example.com", False)
    }
    assert db.scalars(select(Member.role).where(Member.user_id == user.id)).all() == ["node_admin"]


def test_an_entra_user_from_before_accounts_keeps_its_user_and_roles(
    client: TestClient, db: Session, published: ConfigVersion
) -> None:
    token = entra_token("nl@example.com", ["grp-nl-admins"], oid="oid-nl")
    client.get("/v1/me", headers=auth(token))
    user = db.scalar(select(User))
    assert user is not None
    # Back to the state before TEMPA-060: no account, no identity.
    db.execute(update(User).values(account_id=None))
    db.execute(delete(Identity))
    db.execute(delete(Account))
    db.commit()
    response = client.get("/v1/me", headers=auth(token))
    assert response.status_code == 200
    db.expire_all()
    [again] = db.scalars(select(User)).all()
    assert again.id == user.id and again.account_id is not None
    assert db.scalars(select(Member.role).where(Member.user_id == user.id)).all() == ["node_admin"]


# --- row-level security of the global tables -------------------------------------------------------------


@pytest.fixture
def people(owner_engine: Engine, db: Session, tenants: None) -> dict[str, uuid.UUID]:
    """Ann in devleaps only, Bob in acme only, Cas (a consultant) in both."""
    ann = signed_in(owner_engine, login("google", "ann", "ann@example.com", verified=True), "devleaps")
    bob = signed_in(owner_engine, login("google", "bob", "bob@example.com", verified=True), "acme")
    cas = login("github", "cas", "cas@example.com", verified=True)
    signed_in(owner_engine, cas, "devleaps")
    cas_account = signed_in(owner_engine, cas, "acme").account
    return {"ann": ann.account.id, "bob": bob.account.id, "cas": cas_account.id}


@pytest.fixture
def plain(owner_engine: Engine, db: Session) -> Iterator[Session]:
    """A session without a tenant and without the system context (closed before `db` empties the tables)."""
    with Session(owner_engine, expire_on_commit=False) as session:
        yield session
        session.rollback()


def test_without_a_tenant_the_global_tables_are_empty_and_refuse_writes(
    plain: Session, people: dict[str, uuid.UUID]
) -> None:
    assert (count(plain, Account), count(plain, Identity)) == (0, 0)
    with pytest.raises(ProgrammingError, match="row-level security"):
        plain.add(Account(email="x@example.com"))
        plain.flush()


@pytest.mark.parametrize(("tenant", "members"), [("devleaps", {"ann", "cas"}), ("acme", {"bob", "cas"})])
def test_a_tenant_reads_the_accounts_of_its_own_users_only(
    plain: Session, people: dict[str, uuid.UUID], tenant: str, members: set[str]
) -> None:
    bind_tenant(plain, tenant)
    assert set(plain.scalars(select(Account.id))) == {people[p] for p in members}
    assert plain.get(Account, people["bob" if tenant == "devleaps" else "ann"]) is None


@pytest.mark.parametrize("tenant", TENANTS)
def test_a_tenant_never_sees_identities(plain: Session, people: dict[str, uuid.UUID], tenant: str) -> None:
    """Not even its own users' identities: they would show a person's logins elsewhere (other providers,
    other employers' directories)."""
    bind_tenant(plain, tenant)
    assert count(plain, Identity) == 0


def test_a_tenant_cannot_change_accounts_or_identities(plain: Session, people: dict[str, uuid.UUID]) -> None:
    bind_tenant(plain, "devleaps")
    assert plain.execute(update(Account).values(email="mallory@evil.example")).rowcount == 0  # type: ignore[attr-defined]
    assert plain.execute(delete(Account)).rowcount == 0  # type: ignore[attr-defined]
    assert plain.execute(update(Identity).values(email_verified=True)).rowcount == 0  # type: ignore[attr-defined]
    for row in [
        Account(email="planted@example.com"),
        Identity(account_id=people["ann"], provider="google", subject="planted", email_verified=True),
    ]:
        with pytest.raises(ProgrammingError, match="row-level security"):
            plain.add(row)
            plain.flush()
        plain.rollback()


def test_the_system_context_reaches_everything(plain: Session, people: dict[str, uuid.UUID]) -> None:
    with system_context(plain, "test"):
        assert (count(plain, Account), count(plain, Identity)) == (3, 3)
