"""Row-level security (TEMPA-051): the database keeps tenants apart, even for a query without a tenant filter.

Sessions here connect as the table owner (like tempa-api on dev and prd) and do not use the `db` fixture's
system context, except to arrange data.
"""

import ast
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import CursorResult, Delete, Engine, Update, delete, func, select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.db.models import (
    Account,
    Asset,
    Assignment,
    AuditForwarding,
    AuditLog,
    Base,
    BillingAccount,
    BillingEvent,
    BillingInvoice,
    BillingNotice,
    BillingSeatReport,
    ConfigBlob,
    ConfigBundle,
    ConfigDraft,
    ConfigDraftApproval,
    ConfigKillSwitch,
    ConfigRollout,
    ConfigSyncRun,
    ConfigToken,
    ConfigVersion,
    DecideTally,
    DecisionTrail,
    DecisionTrailCommit,
    DecisionTrailPullCommits,
    DecisionTrailSegment,
    DecisionTrailSession,
    DecisionTrailSessionPart,
    Device,
    DeviceAuthorization,
    DirectoryRequest,
    EmailLogin,
    ExceptionRequest,
    FunnelDaily,
    GitConnection,
    Identity,
    Incident,
    InstallationIdentity,
    Invitation,
    JoinRequest,
    KillListEntry,
    LibraryBlob,
    LibraryPack,
    LibraryPackVersion,
    LibrarySubscription,
    McpClient,
    McpConnectState,
    McpGrant,
    McpOAuthClient,
    McpRefreshToken,
    McpUserConnection,
    Member,
    Node,
    NotificationDelivery,
    NotificationEvent,
    NotificationSetting,
    PolicyModule,
    Profile,
    RefreshToken,
    Repo,
    Signup,
    SpentLoginCode,
    TelemetryDeletion,
    Tenant,
    TenantBranding,
    TenantDomain,
    TenantSecret,
    TrailCheckPull,
    TrailCheckRepo,
    TrailCheckResult,
    TrailDeclaration,
    UsageDaily,
    User,
    UserSession,
)
from tempa_api.db.rls import TenantAlreadyBound, bind_tenant, bound_tenant, system_context, system_reason
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_decision_trail import seed_trail
from tests.test_mcp_user_sign_in import seed_sign_in
from tests.test_session_trail import seed_session_trail
from tests.test_tenant_isolation import acme_config
from tests.test_trail_check import seed_trail_check

API_DIR = Path(__file__).parents[1]
TENANTS = ("devleaps", "acme")
MODELS: list[type[Base]] = [
    Tenant,
    Node,
    Repo,
    User,
    Member,
    Device,
    RefreshToken,
    ConfigBlob,
    ConfigBundle,
    ConfigVersion,
    ConfigDraft,
    ConfigRollout,
    ConfigKillSwitch,
    ConfigDraftApproval,
    ExceptionRequest,
    ConfigSyncRun,
    ConfigToken,
    LibrarySubscription,
    Asset,
    Assignment,
    Profile,
    KillListEntry,
    AuditLog,
    DeviceAuthorization,
    Invitation,
    TenantDomain,
    JoinRequest,
    TenantSecret,
    McpGrant,
    McpConnectState,
    McpOAuthClient,
    McpRefreshToken,
    McpUserConnection,
    DirectoryRequest,
    PolicyModule,
    UsageDaily,
    DecideTally,
    BillingAccount,
    BillingSeatReport,
    BillingNotice,
    BillingInvoice,
    AuditForwarding,
    NotificationEvent,
    NotificationDelivery,
    NotificationSetting,
    TenantBranding,
    DecisionTrail,
    DecisionTrailSegment,
    DecisionTrailSession,
    DecisionTrailSessionPart,
    DecisionTrailCommit,
    DecisionTrailPullCommits,
    GitConnection,
    TrailCheckRepo,
    TrailCheckPull,
    TrailCheckResult,
    TrailDeclaration,
]
GLOBAL_MODELS: list[type[Base]] = [
    BillingEvent,
    Account,
    Identity,
    TelemetryDeletion,
    EmailLogin,
    McpClient,
    LibraryPack,
    LibraryBlob,
    LibraryPackVersion,
    Incident,
    Signup,
    FunnelDaily,
    UserSession,
    SpentLoginCode,
    InstallationIdentity,
]
"""Tables without a tenant: their own policies, tested in tests/test_accounts.py (TEMPA-060),
tests/test_lifecycle.py (TEMPA-055), tests/test_email_login.py (TEMPA-063), tests/test_mcp_oauth.py
(TEMPA-092) and tests/test_library.py (TEMPA-117)."""
LIBRARY_POLICIES = ("library_delete", "library_insert", "library_read", "library_update")
GLOBAL_POLICIES = {
    "accounts": (True, True, ("system_only", "tenant_members_read")),
    "identities": (True, True, ("system_only",)),
    "telemetry_deletions": (True, True, ("system_only",)),
    "email_logins": (True, True, ("system_only",)),
    "mcp_clients": (True, True, ("system_only",)),
    "library_packs": (True, True, LIBRARY_POLICIES),
    "library_blobs": (True, True, LIBRARY_POLICIES),
    "library_pack_versions": (True, True, LIBRARY_POLICIES),
    "incidents": (True, True, ("system_only",)),
    "signups": (True, True, ("system_only",)),
    "billing_events": (True, True, ("system_only",)),
    "funnel_daily": (True, True, ("system_only",)),
    "user_sessions": (True, True, ("system_only",)),
    "spent_login_codes": (True, True, ("system_only",)),
    "installation": (True, True, ("system_only",)),
}
MODULES_DIR = API_DIR.parent / "modules"
"""The monorepo's modules (TEMPA-324): their code runs in tempa-api and is reviewed by the same rules. The
public core has no such folder; then only the core is checked."""

POLICIES_BY_MODULE = {
    "cloud": {
        "cloud_installations": (True, True, ("system_only",)),
        "cloud_status_reports": (True, True, ("system_only",)),
    },
}
"""The modules' own tables (the cloud module's fleet, TEMPA-346, migration cloud_0001): not the core's models,
migrated in the test database because the module is installed."""

MODULE_POLICIES = {
    table: policy
    for module, tables in POLICIES_BY_MODULE.items()
    if (MODULES_DIR / module).is_dir()
    for table, policy in tables.items()
}


def seed_tenant(db: Session, tenant: str) -> None:
    """One row or more of every tenant table for `tenant` (its tree and live config are published already)."""
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.tenant_id == tenant))
    node = db.scalar(select(Node).where(Node.tenant_id == tenant, Node.key == "team-platform"))
    assert version is not None and node is not None
    user = User(tenant_id=tenant, subject=f"{tenant}-sub", email=f"dev@{tenant}.example")
    db.add(user)
    db.flush()
    db.add(Member(user_id=user.id, node_id=node.id, role="developer", source="manual"))
    device = Device(user_id=user.id, name=f"{tenant}-laptop")
    db.add(device)
    db.flush()
    db.add(RefreshToken(device_id=device.id, token_hash=f"{tenant}-rt", expires_at=datetime.now(UTC)))
    db.add(
        Asset(
            tenant_id=tenant,
            config_version_id=version.id,
            kind="skill",
            name=f"{tenant}-skill",
            version="1",
            content_hash="sha256:x",
        )
    )
    db.add(Assignment(config_version_id=version.id, node_id=node.id, setting_key="x", mode="open", value={}))
    db.add(Profile(user_id=user.id, repo="", harness="claude-code", config_version_id=version.id, body={}))
    db.add(PolicyModule(tenant_id=tenant, source_hash="0" * 64, opa="1.22.0", entrypoints=[], error="x"))
    db.add(KillListEntry(tenant_id=tenant, asset_kind="skill", asset_name="old", reason="r", created_by="me"))
    draft = ConfigDraft(
        tenant_id=tenant,
        title="draft",
        base_version_id=version.id,
        bundle_id=version.bundle_id or "sha256:none",
        created_by="seed",
    )
    db.add(draft)
    db.flush()
    db.add(ConfigDraftApproval(tenant_id=tenant, draft_id=draft.id, revision=1, approver="seed"))
    db.add(NotificationEvent(tenant_id=tenant, kind="join_request", subject="s", period="p"))
    db.add(
        NotificationDelivery(
            tenant_id=tenant,
            kind="join_request",
            subject="s",
            period="p",
            user_id=user.id,
            mail_subject="m",
            body="b",
        )
    )
    db.add(NotificationSetting(user_id=user.id, tenant_id=tenant, kinds={"fleet_alert": False}))
    db.add(TenantBranding(tenant_id=tenant, display_name=tenant, accent="#1a6dff", updated_by="seed"))
    seed_trail(db, tenant, user.id)
    seed_session_trail(db, tenant, user.id)
    seed_trail_check(db, tenant, user.id)
    seed_sign_in(db, tenant, user.id)
    db.add(
        ExceptionRequest(
            tenant_id=tenant,
            requester_id=user.id,
            decision_id="d" * 32,
            decided_at=datetime.now(UTC),
            tool="Bash",
            verdict="deny",
            policy_ids=["universal"],
            rule_key="Bash:universal",
            node="team-platform",
            reason="seed",
        )
    )
    db.add(
        LibrarySubscription(
            tenant_id=tenant,
            node_id="team-platform",
            pack_id="python-basics",
            version="1.0.0",
            created_by="seed",
        )
    )
    db.add(ConfigSyncRun(tenant_id=tenant, trigger="webhook", outcome="queued", delivery_id=f"{tenant}-1"))
    db.add(ConfigRollout(tenant_id=tenant, version_id=version.id, nodes=["team-data"], created_by="seed"))
    db.add(ConfigKillSwitch(tenant_id=tenant, node=None, mode="minimal", reason="r", created_by="seed"))
    db.add(UsageDaily(tenant_id=tenant, day=date(2026, 11, 1), metric="decide_calls", value=1))
    db.add(DecideTally(tenant_id=tenant, day=date(2026, 11, 1), user_hash="0" * 32, calls=1))
    db.add(
        BillingAccount(tenant_id=tenant, stripe_customer_id=f"cus_{tenant}", subscription_id=f"sub_{tenant}")
    )
    db.add(
        BillingSeatReport(
            tenant_id=tenant,
            month=date(2026, 10, 1),
            active_developers=1,
            quantity=1,
            subscription_id=f"sub_{tenant}",
            status="reported",
        )
    )
    db.add(
        BillingNotice(
            tenant_id=tenant, kind="payment_failed", reference=f"in_{tenant}", subject="s", body="b"
        )
    )
    db.add(
        BillingInvoice(
            id=f"in_{tenant}",
            tenant_id=tenant,
            currency="eur",
            amount_paid=100,
            revenue=100,
            paid_at=datetime.now(UTC),
        )
    )
    db.add(
        ConfigToken(
            tenant_id=tenant,
            name="ci",
            token_hash=f"{tenant}-config-token".ljust(64, "0"),
            prefix=f"tct_{tenant}.",
            created_by="seed",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    db.add(
        DeviceAuthorization(
            tenant_id=tenant,
            device_code_hash=f"{tenant}-dc",
            user_code=f"{tenant[:4].upper()}-0001",
            status="approved",
            user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    db.add(
        Invitation(
            tenant_id=tenant,
            node_id=node.id,
            email=f"new@{tenant}.example",
            role="developer",
            token_hash=f"{tenant}-invite".ljust(64, "0"),
            invited_by="seed",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    domain = TenantDomain(
        tenant_id=tenant,
        domain=f"{tenant}.example",
        token=f"{tenant}-token",
        status="verified",
        created_by="seed",
    )
    db.add(domain)
    db.flush()
    db.add(
        JoinRequest(tenant_id=tenant, user_id=user.id, domain_id=domain.id, email=user.email, node_id=node.id)
    )
    db.add(
        TenantSecret(
            tenant_id=tenant,
            name="git_token",
            kind="git_token",
            ciphertext=b"sealed",
            wrapped_key=b"wrapped",
            kek_id="local-test",
            created_by="seed",
        )
    )
    db.add(Account(id=uuid.uuid5(uuid.NAMESPACE_DNS, tenant), email=user.email))
    if db.get(McpClient, "tmc_seed") is None:
        db.add(McpClient(id="tmc_seed", name="seed", redirect_uris=["https://x.example/cb"], scope="mcp"))
    db.flush()
    grant = McpGrant(
        tenant_id=tenant,
        user_id=user.id,
        account_id=uuid.uuid5(uuid.NAMESPACE_DNS, tenant),
        client_id="tmc_seed",
        provider="google",
        scope="mcp offline_access",
        resource="https://tempa.test/mcp",
        status="active",
        code_hash=f"{tenant}-mcp-code",
        code_challenge="c",
        redirect_uri="https://x.example/cb",
        code_expires_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(grant)
    db.flush()
    db.add(
        McpRefreshToken(
            tenant_id=tenant, grant_id=grant.id, token_hash=f"{tenant}-mcp-rt", expires_at=grant.expires_at
        )
    )
    db.add(
        DirectoryRequest(tenant_id=tenant, partner_id="partner", directory=f"{tenant}-dir", requested_by="x")
    )
    db.add(
        AuditForwarding(
            tenant_id=tenant,
            kind="otlp",
            url=f"https://otel.{tenant}.example/v1/logs",
            secret_name="audit_otlp_credential",
            created_by="seed",
            updated_by="seed",
        )
    )
    audit.record(db, tenant_id=tenant, actor="seed", action=audit.Action.LOGIN)
    db.commit()


@pytest.fixture
def two_tenants(db: Session, tmp_path: Path) -> dict[str, dict[str, int]]:
    """Both tenants with rows in every tenant table, a pending device authorization without a tenant, and the
    number of rows per tenant and table."""
    publish_config(db, CONFIG_FIXTURE, sha="devleaps-1")
    publish_config(db, acme_config(tmp_path), sha="acme-1")
    for tenant in TENANTS:
        seed_tenant(db, tenant)
    db.add(
        DeviceAuthorization(
            tenant_id=None,
            device_code_hash="pending-dc",
            user_code="PEND-0001",
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    db.commit()
    counts: dict[str, dict[str, int]] = {}
    for tenant in TENANTS:
        user_ids = select(User.id).where(User.tenant_id == tenant)
        version_ids = select(ConfigVersion.id).where(ConfigVersion.tenant_id == tenant)
        device_ids = select(Device.id).where(Device.user_id.in_(user_ids))
        filters = {
            "tenants": Tenant.id == tenant,
            "members": Member.user_id.in_(user_ids),
            "devices": Device.user_id.in_(user_ids),
            "refresh_tokens": RefreshToken.device_id.in_(device_ids),
            "assignments": Assignment.config_version_id.in_(version_ids),
            "profiles": Profile.user_id.in_(user_ids),
        }
        counts[tenant] = {}
        for model in MODELS:
            table = model.__tablename__
            where = filters.get(table)
            if where is None:
                where = model.__table__.c.tenant_id == tenant
            counts[tenant][table] = db.scalar(select(func.count()).select_from(model).where(where)) or 0
            assert counts[tenant][table] > 0, table
    return counts


@pytest.fixture
def plain(owner_engine: Engine, db: Session) -> Iterator[Session]:
    """A session like a request's before authentication: no tenant, no system context. (Closed before `db`
    empties the tables, which would otherwise wait for its open transaction.)"""
    with Session(owner_engine, expire_on_commit=False) as session:
        yield session
        session.rollback()


def visible(session: Session, model: type[Base]) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def changed(session: Session, statement: Update | Delete) -> int:
    result = session.execute(statement)
    assert isinstance(result, CursorResult)
    return result.rowcount


# --- the policies ---------------------------------------------------------------------------------------


def test_every_table_forces_row_level_security(db: Session) -> None:
    rows = db.execute(
        text(
            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
            "coalesce(array_agg(p.polname::text ORDER BY p.polname) FILTER (WHERE p.polname IS NOT NULL), "
            "'{}') AS policies "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_policy p ON p.polrelid = c.oid "
            "WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname NOT LIKE 'alembic\\_version%' "
            "GROUP BY c.relname, c.relrowsecurity, c.relforcerowsecurity"
        )
    ).all()
    tables = {r.relname: (r.relrowsecurity, r.relforcerowsecurity, tuple(r.policies)) for r in rows}
    core = {m.__tablename__ for m in [*MODELS, *GLOBAL_MODELS]}
    assert core == set(Base.metadata.tables)
    assert set(tables) == core | set(MODULE_POLICIES)
    expected = (
        {m.__tablename__: (True, True, ("tenant_isolation",)) for m in MODELS}
        | GLOBAL_POLICIES
        | MODULE_POLICIES
    )
    assert tables == expected


def test_the_app_role_is_neither_superuser_nor_bypasses_rls(plain: Session) -> None:
    """Superusers and BYPASSRLS roles skip every policy, FORCE or not; the tests run as an owner like prd."""
    row = plain.execute(
        text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
    ).one()
    assert (row.rolsuper, row.rolbypassrls) == (False, False)


@pytest.mark.parametrize("tenant", TENANTS)
def test_a_query_without_tenant_filter_sees_only_its_tenant(
    plain: Session, two_tenants: dict[str, dict[str, int]], tenant: str
) -> None:
    bind_tenant(plain, tenant)
    assert {m.__tablename__: visible(plain, m) for m in MODELS} == two_tenants[tenant]
    assert plain.scalars(select(Tenant.id)).all() == [tenant]
    assert set(plain.scalars(select(Node.tenant_id))) == {tenant}
    assert set(plain.scalars(select(User.tenant_id))) == {tenant}


@pytest.mark.parametrize("tenant", TENANTS)
def test_a_tenant_cannot_change_the_other_tenants_rows(
    plain: Session, two_tenants: dict[str, dict[str, int]], tenant: str
) -> None:
    other = next(t for t in TENANTS if t != tenant)
    bind_tenant(plain, tenant)
    assert changed(plain, update(Node).where(Node.tenant_id == other).values(name="x")) == 0
    assert changed(plain, delete(KillListEntry)) == 1  # its own entry only
    assert changed(plain, update(Device).values(name="renamed")) == 1
    plain.rollback()

    with pytest.raises(ProgrammingError, match="row-level security"):
        plain.add(Node(tenant_id=other, key="sneaky", kind="team", name="x", path=f"{other}.sneaky"))
        plain.flush()


def test_a_tenant_cannot_attach_rows_to_the_other_tenants_parents(
    plain: Session, db: Session, two_tenants: dict[str, dict[str, int]]
) -> None:
    acme_user = db.scalar(select(User.id).where(User.tenant_id == "acme"))
    acme_node = db.scalar(select(Node.id).where(Node.tenant_id == "acme", Node.key == "team-platform"))
    devleaps_user = db.scalar(select(User.id).where(User.tenant_id == "devleaps"))
    assert acme_user and acme_node and devleaps_user
    bind_tenant(plain, "devleaps")
    for row in [
        Device(user_id=acme_user, name="planted"),
        Member(user_id=devleaps_user, node_id=acme_node, role="platform_owner", source="manual"),
    ]:
        with pytest.raises(ProgrammingError, match="row-level security"):
            plain.add(row)
            plain.flush()
        plain.rollback()


# --- fail closed ----------------------------------------------------------------------------------------


def test_without_a_tenant_every_table_is_empty(
    plain: Session, two_tenants: dict[str, dict[str, int]]
) -> None:
    assert {m.__tablename__: visible(plain, m) for m in MODELS} == {m.__tablename__: 0 for m in MODELS}


@pytest.mark.parametrize(
    "row",
    [
        Tenant(id="new", name="New"),
        KillListEntry(tenant_id="devleaps", asset_kind="skill", asset_name="x", reason="r", created_by="me"),
        DeviceAuthorization(
            tenant_id=None,
            device_code_hash="x",
            user_code="XXXX-0000",
            expires_at=datetime.now(UTC),
        ),
    ],
    ids=["tenant", "kill-list", "pending-device-authorization"],
)
def test_without_a_tenant_writes_are_refused(
    plain: Session, two_tenants: dict[str, dict[str, int]], row: Base
) -> None:
    with pytest.raises(ProgrammingError, match="row-level security"):
        plain.add(row)
        plain.flush()


def test_without_a_tenant_updates_and_deletes_change_nothing(
    plain: Session, two_tenants: dict[str, dict[str, int]], db: Session
) -> None:
    assert changed(plain, update(Device).values(name="x")) == 0
    assert changed(plain, delete(KillListEntry)) == 0
    plain.commit()
    assert visible(db, KillListEntry) == 2


def test_the_tenant_is_set_on_every_transaction_and_never_leaks(
    owner_engine: Engine, two_tenants: dict[str, dict[str, int]]
) -> None:
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        assert session.scalar(text("SELECT current_setting('tempa.tenant_id', true)")) == "acme"
        session.commit()
        # A new transaction: the after_begin hook sets the tenant again.
        assert session.scalars(select(Tenant.id)).all() == ["acme"]
        session.commit()
    # The same pooled connection, a new session without a tenant: nothing carried over (SET LOCAL).
    with Session(owner_engine) as session:
        assert session.scalar(text("SELECT current_setting('tempa.tenant_id', true)")) in (None, "")
        assert session.scalar(text("SELECT current_setting('tempa.system', true)")) in (None, "")
        assert visible(session, Tenant) == 0


def test_binding_applies_to_the_running_transaction(
    plain: Session, two_tenants: dict[str, dict[str, int]]
) -> None:
    assert visible(plain, Tenant) == 0  # a transaction is running now
    bind_tenant(plain, "devleaps")
    assert plain.scalars(select(Tenant.id)).all() == ["devleaps"]


def test_a_session_works_for_one_tenant_only(plain: Session) -> None:
    bind_tenant(plain, "devleaps")
    bind_tenant(plain, "devleaps")  # the same tenant again is fine
    with pytest.raises(TenantAlreadyBound):
        bind_tenant(plain, "acme")
    with pytest.raises(ValueError):
        bind_tenant(plain, "")
    assert bound_tenant(plain) == "devleaps"


# --- system context -------------------------------------------------------------------------------------


def test_the_system_context_sees_every_tenant_and_ends_with_its_block(
    plain: Session, two_tenants: dict[str, dict[str, int]]
) -> None:
    bind_tenant(plain, "acme")
    with system_context(plain, "test"):
        assert system_reason(plain) == "test"
        assert set(plain.scalars(select(Tenant.id))) == {"devleaps", "acme"}
        assert visible(plain, DeviceAuthorization) == 3  # the pending one without a tenant too
    assert system_reason(plain) is None
    assert plain.scalars(select(Tenant.id)).all() == ["acme"]


def test_the_system_context_ends_when_its_block_fails(
    plain: Session, two_tenants: dict[str, dict[str, int]]
) -> None:
    with pytest.raises(RuntimeError), system_context(plain, "test"):
        assert visible(plain, Tenant) == 2
        raise RuntimeError("boom")
    assert system_reason(plain) is None
    assert visible(plain, Tenant) == 0


def test_the_system_context_ends_after_a_failed_statement(
    plain: Session, two_tenants: dict[str, dict[str, int]]
) -> None:
    with pytest.raises(ProgrammingError), system_context(plain, "test"):
        plain.execute(text("SELECT no_such_column FROM tenants"))
    plain.rollback()
    assert system_reason(plain) is None
    assert visible(plain, Tenant) == 0


def test_the_system_context_flushes_its_writes_before_it_ends(plain: Session) -> None:
    with system_context(plain, "test"):
        plain.add(Tenant(id="fresh", name="Fresh"))
    plain.commit()  # would be refused if the insert were flushed only now, without a tenant
    with system_context(plain, "test"):
        assert plain.get(Tenant, "fresh") is not None


def test_pending_device_authorizations_are_reachable_in_the_system_context_only(
    owner_engine: Engine, two_tenants: dict[str, dict[str, int]]
) -> None:
    pending = select(DeviceAuthorization).where(DeviceAuthorization.user_code == "PEND-0001")
    for tenant in TENANTS:
        with Session(owner_engine) as session:
            bind_tenant(session, tenant)
            assert session.scalar(pending) is None
    with Session(owner_engine) as session, system_context(session, "test"):
        assert session.scalar(pending) is not None


SYSTEM_CONTEXT_CALL_SITES = {
    ("tempa_api/tenancy.py", "tenant_for_entra", "entra sign-in to tenant mapping"),
    # TEMPA-283: the browser comes back from an MCP server's sign-in with only the state; the flow's row says
    # whose it is, checked against the browser's binding cookie before anything else happens.
    ("tempa_api/routes/mcp_sign_in.py", "connect_callback", "mcp sign-in: callback"),
    ("tempa_api/services/accounts.py", "sign_in", "sign-in: identities and accounts"),
    # TEMPA-066: one account's own users in other tenants, and the tenant an invite token selects.
    (
        "tempa_api/services/accounts.py",
        "member_in",
        "tenant switch: the account's own user in the chosen tenant",
    ),
    ("tempa_api/services/accounts.py", "tenants_of", "the signed-in account's own tenants"),
    # TEMPA-212: the signed-in person's own logins (identities are global): list, add, remove, and whether
    # the account holds Entra-group roles in some tenant (yes or no).
    ("tempa_api/services/accounts.py", "logins_of", "account: the person's own logins"),
    ("tempa_api/services/accounts.py", "add_login", "account: the person's own logins"),
    ("tempa_api/services/accounts.py", "remove_login", "account: the person's own logins"),
    ("tempa_api/services/accounts.py", "directory_managed", "account: the person's own logins"),
    ("tempa_api/services/memberships.py", "invitation_tenant", "invite token: the invitation's tenant"),
    # TEMPA-222: what an invite is, before anyone accepts it (by the token's hash), and whether the person's
    # account has a verified login with the invited address.
    ("tempa_api/services/memberships.py", "preview_invitation", "invite token: the invitation's tenant"),
    # TEMPA-229: the sessions of Tempa-issued sign-ins and the spent login codes are global (no tenant yet
    # when a code is redeemed); each call reads or writes one session (or code) by its id.
    ("tempa_api/services/user_sessions.py", "start", "user sessions: the sign-in's own session"),
    ("tempa_api/services/user_sessions.py", "ensure_active", "user sessions: the sign-in's own session"),
    ("tempa_api/services/user_sessions.py", "rotate", "user sessions: the sign-in's own session"),
    ("tempa_api/services/user_sessions.py", "revoke", "user sessions: the sign-in's own session"),
    ("tempa_api/services/user_sessions.py", "spend_code", "user sessions: spent login codes"),
    ("tempa_api/services/accounts.py", "has_verified_address", "account: the person's own logins"),
    # TEMPA-065: whether another tenant verified a domain (yes or no only), and the periodic DNS recheck of
    # every tenant's verified domains (claims due rows, then records each outcome on its own row).
    ("tempa_api/services/domains.py", "verified_elsewhere", "domain claim: verified by another tenant"),
    ("tempa_api/services/domains.py", "claim_due", "domain recheck: verified domains of every tenant"),
    ("tempa_api/services/domains.py", "record_recheck", "domain recheck: verified domains of every tenant"),
    # #579: a poll naming another tenant than the confirmed one spends the pending authorization.
    ("tempa_api/routes/device.py", "_device_code_grant", "device authorization: not the confirmed tenant"),
    ("tempa_api/services/tenant_settings.py", "config_sources", "config sources of every tenant"),
    ("tempa_api/routes/device.py", "device_code", "device authorization: new code"),
    ("tempa_api/routes/device.py", "device_submit", "device authorization: enter code"),
    ("tempa_api/routes/device.py", "_next_step", "device authorization: enter code"),
    ("tempa_api/routes/device.py", "device_callback", "device authorization: sign-in callback"),
    # TEMPA-211: a sign-in for a code waits for the confirmation page, whose POST approves or refuses it.
    ("tempa_api/routes/device.py", "approve_authorization", "device authorization: signed in"),
    ("tempa_api/routes/device.py", "confirm_device", "device authorization: confirm"),
    # TEMPA-062: Google and GitHub sign-ins have no directory. Before the tenant is chosen: the login's own
    # account (its identity, or the one account its verified address links to), the device authorization
    # being signed in for (no tenant yet), and the one tenant that verified the login's e-mail domain.
    ("tempa_api/routes/device.py", "pending_authorization", "device authorization: provider sign-in"),
    # TEMPA-335, tempa-admin: the first platform owner's tenant (created when it is not there yet), and the
    # support bundle's counts of recent failures per tenant (counts and times only, no error text).
    ("tempa_api/admin/__init__.py", "bootstrap_owner", "admin: bootstrap the first platform owner"),
    ("tempa_api/admin/__init__.py", "recent_errors", "admin: support bundle error counts"),
    # TEMPA-336: the installation's OIDC provider is the home tenant's directory; before the tenant is chosen,
    # whether the login's groups get a role from the home tenant's live config (and its name and status).
    (
        "tempa_api/services/signin_tenant.py",
        "oidc_directory",
        "oidc sign-in: the home tenant's group bindings",
    ),
    (
        "tempa_api/services/accounts.py",
        "account_of",
        "sign-in: the login's account before the tenant is chosen",
    ),
    (
        "tempa_api/services/domains.py",
        "tenant_for_domain",
        "sign-in: the tenant a verified e-mail domain joins",
    ),
    # TEMPA-063: the e-mail sign-in's own requests (a global, system-only table: nobody is in a tenant yet),
    # and the tenants with a pending invite for a verified address (ids and names only).
    ("tempa_api/auth/email_login.py", "issue", "e-mail sign-in: one-time links and codes"),
    ("tempa_api/auth/email_login.py", "redeem_link", "e-mail sign-in: one-time links and codes"),
    ("tempa_api/auth/email_login.py", "redeem_code", "e-mail sign-in: one-time links and codes"),
    (
        "tempa_api/services/memberships.py",
        "invited_tenants",
        "sign-in: the tenants that invited a verified address",
    ),
    # TEMPA-061: whether an Entra e-mail's domain is verified by some tenant (yes or no only), for the rule
    # when a sign-in from a directory no tenant claims has a verified e-mail.
    (
        "tempa_api/services/domains.py",
        "verified_anywhere",
        "sign-in: is an Entra e-mail's domain verified by a tenant",
    ),
    # TEMPA-113: the name (nothing else) of the tenant a device code asked for, before anyone signed in, and
    # a code refused for good.
    ("tempa_api/routes/device.py", "deny_authorization", "device authorization: refuse"),
    ("tempa_api/routes/device.py", "_device_code_grant", "device authorization: code polling"),
    ("tempa_api/routes/device.py", "_refresh_grant", "refresh token lookup"),
    # TEMPA-092: MCP OAuth. Registered clients are global (system-only, like identities); an authorization
    # code, refresh token or revoked token is all a client presents, so its grant is found before the tenant
    # is known, and the session is then bound to the grant's tenant. The operators see the client list with
    # connection counts (no people).
    ("tempa_api/services/mcp_oauth.py", "register_client", "mcp oauth: registered clients"),
    ("tempa_api/services/mcp_oauth.py", "find_client", "mcp oauth: registered clients"),
    ("tempa_api/services/mcp_oauth.py", "_touch_client", "mcp oauth: registered clients"),
    ("tempa_api/services/mcp_oauth.py", "list_clients", "operator: MCP clients"),
    ("tempa_api/services/mcp_oauth.py", "redeem_code", "mcp oauth: authorization code"),
    ("tempa_api/services/mcp_oauth.py", "refresh", "mcp oauth: refresh token lookup"),
    ("tempa_api/services/mcp_oauth.py", "revoke", "mcp oauth: revocation lookup"),
    # TEMPA-093: a connection moves to another of the person's tenants: the target is checked (membership
    # through `member_in`, status, login policy) and the new grant written there, before the session (bound to
    # the connection's tenant) marks the old one.
    ("tempa_api/services/mcp_oauth.py", "switch_tenant", "mcp oauth: switch a connection's tenant"),
    ("tempa_api/audit/__main__.py", "run_verify", "audit chain verification"),
    ("tempa_api/services/lifecycle.py", "purge_deleted_tenants", "audit purge job: deleted tenants"),
    # The installation's operators (TEMPA-055): only behind `require_operator`, each on one named tenant
    # (or the tenant list); the export reads through a session bound to the exported tenant instead.
    ("tempa_api/services/lifecycle.py", "list_tenants", "operator: list tenants"),
    ("tempa_api/services/lifecycle.py", "get_tenant", "operator: list tenants"),
    ("modules/cloud/tempa_cloud/services/operator_tenants.py", "create_tenant", "operator: create a tenant"),
    ("tempa_api/services/lifecycle.py", "set_status", "operator: change a tenant's status"),
    ("tempa_api/services/lifecycle.py", "record_export", "operator: export a tenant"),
    ("tempa_api/services/lifecycle.py", "delete_tenant", "operator: delete a tenant"),
    # TEMPA-130, TEMPA-337: a restore or an import checks the id is free (also against pending telemetry
    # deletions) and the partner exists, writes the accounts behind the users (global), and records it in the
    # home tenant. The tenant's own rows are written through the session bound to it, under its RLS policies.
    ("tempa_api/services/tenant_restore.py", "_write_tenant", "operator: restore a tenant"),
    # The restore drill: fictional tenants in a scratch database it creates on a local server only.
    ("tempa_api/restore/drill.py", "seed", "restore drill: fictional tenants"),
    ("tempa_api/restore/drill.py", "verify_chains", "restore drill: fictional tenants"),
    ("tempa_api/services/lifecycle.py", "run_telemetry_deletion", "operator: telemetry deletions"),
    ("tempa_api/services/lifecycle.py", "telemetry_deletions", "operator: telemetry deletions"),
    # The operator console (TEMPA-057): aggregates per tenant (no person's data) and the operator keys of one
    # named tenant; the support view reads through a session bound to the tenant instead.
    ("tempa_api/services/operator_console.py", "overview", "operator: tenant overview"),
    # The tenant list searched and paged (TEMPA-253): tenant rows, the count of every match and whether each
    # has a platform owner of its own (a state, no e-mail).
    ("tempa_api/services/operator_console.py", "tenant_page", "operator: a page of tenants"),
    (
        "tempa_api/services/operator_console.py",
        "update_operator_settings",
        "operator: change a tenant's operator settings",
    ),
    # Partner tenants (TEMPA-168). A partner reaches its clients only through these helpers, each limited to
    # `partner_id = the caller's tenant` (another partner's clients never match; a wider RLS policy on
    # tenants was rejected, see services/partners.py): the client list with counts (aggregates, no person's
    # data), creating a client (id and directory claims are global), a client's status and directory
    # requests. Everything inside a client (partner roles, the export) runs in a session bound to it. The
    # client's admins read their partner's name only. Operators set partner relationships and decide
    # directory requests.
    ("modules/cloud/tempa_cloud/services/partners.py", "clients", "partner: the partner's own clients"),
    # The client list searched and paged (TEMPA-253): the same rows, filtered on the partner first; adds the
    # plan and payer (tenant columns) and whether a platform owner joined or is invited (a state, no e-mail).
    (
        "modules/cloud/tempa_cloud/services/partners.py",
        "client_page",
        "partner: a page of the partner's own clients",
    ),
    ("modules/cloud/tempa_cloud/services/partners.py", "create_client", "partner: create a client tenant"),
    (
        "modules/cloud/tempa_cloud/services/partners.py",
        "request_directory",
        "partner: request a client's directory",
    ),
    (
        "modules/cloud/tempa_cloud/services/partners.py",
        "set_client_status",
        "partner: change a client's status",
    ),
    ("tempa_api/services/tenant_list.py", "partner_name", "partner: the client's partner's name"),
    # Partner content (TEMPA-169): per client of the partner, its subscriptions to the partner's own packs
    # (pack, pinned version, status, the version of an open proposal); limited to the partner both as the
    # client's partner and as the pack's publisher; nothing of the client's own config.
    (
        "modules/cloud/tempa_cloud/services/partners.py",
        "client_pack_status",
        "partner: its packs in its own clients",
    ),
    ("modules/cloud/tempa_cloud/services/partners.py", "set_partner", "operator: partner relationships"),
    ("modules/cloud/tempa_cloud/services/partners.py", "directory_requests", "operator: directory requests"),
    (
        "modules/cloud/tempa_cloud/services/partners.py",
        "decide_directory_request",
        "operator: directory requests",
    ),
    # Plans (TEMPA-071): an operator puts any tenant on a plan; a partner only a tenant whose partner_id is
    # its own tenant (404 otherwise). One row's plan column, audited in the tenant.
    ("modules/cloud/tempa_cloud/services/plans.py", "set_plan", "operator: a tenant's plan"),
    ("modules/cloud/tempa_cloud/services/plans.py", "set_plan", "partner: its own client's plan"),
    # The starter library (TEMPA-117): installation packs have no tenant, so only the system context writes
    # them, behind `require_operator`; the operators' list sees every pack (private and partners' ones too).
    # Tenants read packs through their own bound session (the library tables' policies).
    # TEMPA-080: the GitHub App's webhook finds the tenant of an installation; a second binding is refused.
    (
        "tempa_api/services/github_app.py",
        "tenant_for_installation",
        "github app: the tenant of an installation",
    ),
    ("tempa_api/services/library.py", "publish", "operator: publish a library pack"),
    ("tempa_api/services/library.py", "yank", "operator: yank a library pack version"),
    ("tempa_api/services/library.py", "set_visibility", "operator: change a library pack's visibility"),
    ("tempa_api/services/library.py", "all_packs", "operator: library packs"),
    # Library pack subscriptions (TEMPA-118): the update proposals job finds the active tenants with an active
    # subscription (tenant ids only), then proposes in a session bound to each tenant, which sees only the
    # packs that tenant may see.
    (
        "tempa_api/services/subscriptions.py",
        "tenants_to_propose",
        "library: tenants with pack subscriptions",
    ),
    # Usage metering (TEMPA-072): the job lists the tenant ids to meter (then meters each in a session bound
    # to it); the operators read every tenant's metered counts (no person: counts only).
    ("tempa_api/services/usage.py", "tenants_to_meter", "usage metering: tenant ids"),
    # Retention purge (TEMPA-285): the job lists the tenant ids not being deleted (ids only), then works out
    # each one's retention and records its purge in a session bound to it.
    ("tempa_api/services/telemetry_retention.py", "tenants_to_purge", "retention purge: tenant ids"),
    # Audit forwarding (TEMPA-133): the job lists the tenants whose destination is due (ids only), then
    # delivers each in a session bound to it.
    (
        "tempa_api/services/audit_forwarding.py",
        "tenants_to_forward",
        "audit forwarding: tenants with a destination",
    ),
    # The decision trail check: the job lists the connections that are due (ids only), then works on each in a
    # session bound to its tenant.
    (
        "tempa_api/services/trail_check_sync.py",
        "due",
        "decision trail check: connections that are due",
    ),
    # Notifications (TEMPA-279): the job lists the active tenants (ids only), then handles each in a session
    # bound to it.
    ("tempa_api/services/notification_jobs.py", "active_tenants", "notifications: the tenants to notify for"),
    # The evidence report (TEMPA-134): the installation's status page incidents of the period (global and
    # public; who posted them is not read).
    (
        "modules/evidence/tempa_evidence/evidence_report.py",
        "incidents_of",
        "evidence report: the status page's incidents",
    ),
    ("tempa_api/services/usage.py", "usage_of_every_tenant", "operator: usage of every tenant"),
    # Billing (TEMPA-073): the seat job lists the tenant ids with a billed subscription (then reports each in
    # a session bound to it).
    ("modules/cloud/tempa_cloud/services/billing.py", "billed_tenants", "billing: subscribed tenant ids"),
    # TEMPA-077: a Stripe webhook names a customer, not a tenant: its event id is claimed in the global
    # `billing_events` and the tenant is found by its Stripe customer, then the event is applied in a session
    # bound to it. The dunning job lists the tenants in a dunning round; a suspension after non-payment writes
    # the tenant's status and both tenants' audit entries; operators read every tenant's paid revenue.
    (
        "modules/cloud/tempa_cloud/services/billing_events.py",
        "tenant_of_customer",
        "billing webhook: the tenant of a Stripe customer",
    ),
    ("modules/cloud/tempa_cloud/services/billing_events.py", "claim", "billing webhook: events by id"),
    ("modules/cloud/tempa_cloud/services/billing_events.py", "finish", "billing webhook: events by id"),
    ("modules/cloud/tempa_cloud/services/dunning.py", "tenants_in_dunning", "billing: tenants in dunning"),
    (
        "modules/cloud/tempa_cloud/services/dunning.py",
        "set_billing_suspension",
        "billing: suspend or lift a suspension after non-payment",
    ),
    (
        "modules/cloud/tempa_cloud/services/dunning.py",
        "revenue_by_tenant",
        "operator: revenue of every tenant",
    ),
    # TEMPA-074: the plan change job lists the tenants with a downgrade or a grace end due (ids only).
    ("modules/cloud/tempa_cloud/services/plan_changes.py", "tenants_due", "billing: plan changes due"),
    # TEMPA-170: a partner's clients billed to it (ids and names, limited to partner_id = the partner) and
    # their month's active developers (counts) for its seats; the partner sets and reads who pays for its own
    # clients (one row's billed_to, and whether the client has a live subscription of its own).
    (
        "modules/cloud/tempa_cloud/services/billing.py",
        "wholesale_clients",
        "billing: a partner's wholesale clients",
    ),
    (
        "modules/cloud/tempa_cloud/services/billing.py",
        "wholesale_active",
        "billing: a partner's wholesale clients' active developers",
    ),
    (
        "modules/cloud/tempa_cloud/services/partner_billing.py",
        "set_billed_to",
        "partner: its own client's billing",
    ),
    (
        "modules/cloud/tempa_cloud/services/partner_billing.py",
        "clients_billing",
        "partner: its clients' billing",
    ),
    # The status page (TEMPA-131): incidents are global and system-only. Operators read and write them behind
    # `require_operator`; the public status reads what is shown (no person: who posted stays in the audit
    # log); a notification draft reads the platform owners' addresses of the active tenants (e-mail only).
    ("tempa_api/services/incidents.py", "list_incidents", "operator: incidents"),
    ("tempa_api/services/incidents.py", "get_incident", "operator: incidents"),
    ("tempa_api/services/incidents.py", "create_incident", "operator: incidents"),
    ("tempa_api/services/incidents.py", "update_incident", "operator: incidents"),
    ("tempa_api/services/incidents.py", "shown_incidents", "public status: incidents"),
    (
        "tempa_api/services/incidents.py",
        "tenant_admins",
        "operator: incident notification recipients",
    ),
    # Self-serve signup (TEMPA-105): whether one tenant id is free (yes or no), one account's own signups
    # (its count against its allowance), creating the organisation (the tenant, its audit entries in the new
    # and the home tenant, the signups row) and the operators' allowance per account (one address).
    ("modules/cloud/tempa_cloud/services/signup.py", "check_id", "signup: is a tenant id free"),
    ("modules/cloud/tempa_cloud/services/signup.py", "may_sign_up", "signup: the account's own signups"),
    ("modules/cloud/tempa_cloud/services/signup.py", "create", "signup: create an organisation"),
    ("modules/cloud/tempa_cloud/services/signup.py", "set_allowance", "operator: signup allowances"),
    # Funnel analytics (TEMPA-108): a global counter per day and step, and the operators' report, which also
    # reads each tenant's first device and first decide day (aggregates only: no tenant or person returned).
    ("modules/cloud/tempa_cloud/services/funnel.py", "record", "funnel: count a step"),
    ("modules/cloud/tempa_cloud/services/funnel.py", "report", "operator: funnel"),
    # TEMPA-282, behind `require_operator`: the tenants stuck at a funnel step with their owner's contact, and
    # the operators' search for tenants, people (e-mail) and devices across tenants (audited per search).
    ("modules/cloud/tempa_cloud/services/funnel.py", "stuck", "operator: stuck tenants"),
    ("tempa_api/services/operator_search.py", "search", "operator: search"),
    # TEMPA-053: the operator's KEK maintenance (status counts per KEK id; re-wrap after a rotation).
    ("tempa_api/secret_store/__main__.py", "main", "secret store maintenance"),
    ("tempa_api/devtools.py", "main", "devtools seed"),
    ("migrations/env.py", "run_migrations_online", "migrations"),
    # TEMPA-346: the opt-in status report reads the installation's own id (global, system-only) and counts the
    # people with a device seen in 30 days over every tenant (a number only, never who).
    ("tempa_api/status_report.py", "installation_id", "status report: the installation id"),
    ("tempa_api/status_report.py", "developers", "status report: developer count"),
    # TEMPA-346, the cloud module's fleet tables (global, system-only): an installation's report behind its
    # own token, and the operators' fleet view and token changes behind `require_operator`.
    ("modules/cloud/tempa_cloud/fleet.py", "receive", "fleet: a status report"),
    ("modules/cloud/tempa_cloud/fleet.py", "fleet", "operator: the fleet"),
    ("modules/cloud/tempa_cloud/fleet.py", "create_installation", "operator: add an installation"),
    ("modules/cloud/tempa_cloud/fleet.py", "_set_token", "operator: an installation's token"),
}
"""Every place that sees across tenants. Adding one is a security decision: review it, then list it here."""


def source_files() -> list[tuple[str, Path]]:
    """tempa-api's code and migrations, relative to api/, and the modules' code (not their tests), relative to
    the repository."""
    core = [*(API_DIR / "tempa_api").rglob("*.py"), *(API_DIR / "migrations").rglob("*.py")]
    found = [(str(path.relative_to(API_DIR)), path) for path in core]
    if MODULES_DIR.is_dir():
        for path in sorted(MODULES_DIR.rglob("*.py")):
            relative = path.relative_to(MODULES_DIR.parent)
            if "tests" not in relative.parts:
                found.append((str(relative), path))
    return found


def system_context_calls() -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for name, path in source_files():
        tree = ast.parse(path.read_text())
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "system_context"
                ):
                    reason = node.args[1] if len(node.args) > 1 else None
                    assert isinstance(reason, ast.Constant), f"{path}: give system_context a literal reason"
                    found.add((name, function.name, str(reason.value)))
    return found


def in_checkout(name: str) -> bool:
    """A reviewed file of a module counts only where the module is in the checkout (not the public core)."""
    return not name.startswith("modules/") or (MODULES_DIR.parent / name).is_file()


def test_every_system_context_call_site_is_reviewed() -> None:
    expected = {site for site in SYSTEM_CONTEXT_CALL_SITES if in_checkout(site[0])}
    assert system_context_calls() == expected


def test_only_the_rls_module_sets_the_settings() -> None:
    """Nobody sets tempa.system or tempa.tenant_id by hand, around `system_context` and `bind_tenant`."""
    allowed = {
        "tempa_api/db/rls.py",
        "migrations/versions/0005_row_level_security.py",
        "migrations/versions/0007_accounts_and_identities.py",  # the policies of accounts and identities
        "migrations/versions/0009_memberships_and_invites.py",  # the policy of invitations
        "migrations/versions/0011_tenant_lifecycle.py",  # telemetry_deletions' policy, the audit log purge
        "migrations/versions/0012_verified_domains.py",  # the policies of tenant_domains and join_requests
        "migrations/versions/0013_email_logins.py",  # the policy of email_logins
        "migrations/versions/0014_tenant_secrets.py",  # the policy of tenant_secrets
        "migrations/versions/0017_config_store.py",  # the policies of config_blobs and config_bundles
        "migrations/versions/0019_mcp_oauth.py",  # the policies of the MCP OAuth tables
        "migrations/versions/0021_config_drafts.py",  # the policy of config_drafts
        "migrations/versions/0022_partner_tenants.py",  # the policy of directory_requests
        "migrations/versions/0023_library_packs.py",  # the library's policies and immutability trigger
        "migrations/versions/0026_library_subscriptions.py",  # the policy of library_subscriptions
        "migrations/versions/0027_policy_modules.py",  # the policy of policy_modules
        "migrations/versions/0029_config_sync_runs.py",  # the policy of config_sync_runs
        "migrations/versions/0030_config_tokens.py",  # the policy of config_tokens
        "migrations/versions/0031_usage_metering.py",  # the policies of usage_daily and decide_tally
        "migrations/versions/0032_incidents.py",  # the policy of incidents
        "migrations/versions/0034_billing_accounts.py",  # the policies of the billing tables
        "migrations/versions/0036_signups.py",  # the policy of signups
        "migrations/versions/0037_billing_events.py",  # billing events, notices and invoices
        "migrations/versions/0040_funnel_daily.py",  # the policy of funnel_daily
        "migrations/versions/0042_config_rollouts.py",  # the policies of config_rollouts and kill switches
        "migrations/versions/0043_draft_approvals.py",  # the policy of config_draft_approvals
        "migrations/versions/0045_audit_forwarding.py",  # the policy of audit_forwarding
        "migrations/versions/0053_audit_purge_by_job.py",  # the audit purge job checks the system context
        "migrations/versions/0049_user_sessions.py",  # the policies of user_sessions and spent_login_codes
        "migrations/versions/0058_exception_requests.py",  # the policy of exception_requests
        "migrations/versions/0060_notifications.py",  # the policies of the notification tables
        "migrations/versions/0063_tenant_branding.py",  # the policy of tenant_branding
        "migrations/versions/0055_mcp_user_connections.py",  # the policies of the MCP sign-in tables
        "migrations/versions/0064_decision_trails.py",  # the policies of the decision trail tables
        "migrations/versions/0068_decision_trail_sessions.py",  # and of the session trails'
        "migrations/versions/0069_decision_trail_commits.py",  # and of their commits
        "migrations/versions/0070_trail_checks.py",  # and of the check on pull requests
        "migrations/versions/0065_telemetry_store_postgres.py",  # the telemetry store's policies
        "migrations/versions/0066_installation_identity.py",  # the policy of installation
        # the policies of the cloud module's fleet tables
        "modules/cloud/tempa_cloud/migrations/cloud_0001_fleet.py",
    }
    offenders = [
        name
        for name, path in source_files()
        if name not in allowed
        and any(s in path.read_text() for s in ("tempa.system", "set_config", "tempa.tenant_id'"))
    ]
    assert offenders == []


# --- the audit chain per tenant -------------------------------------------------------------------------


def test_each_tenant_has_its_own_audit_chain(owner_engine: Engine, db: Session) -> None:
    for i in range(3):
        for tenant in TENANTS:
            audit.record(db, tenant_id=tenant, actor=f"a{i}", action=audit.Action.LOGIN)
    db.commit()
    for tenant in TENANTS:
        rows = db.scalars(select(AuditLog).where(AuditLog.tenant_id == tenant).order_by(AuditLog.id)).all()
        assert rows[0].prev_hash == audit.GENESIS
        assert [r.prev_hash for r in rows[1:]] == [r.hash for r in rows[:-1]]
        # A tenant verifies its own chain under RLS, without seeing the other's rows.
        with Session(owner_engine) as session:
            bind_tenant(session, tenant)
            assert audit.verify(session) == audit.VerifyResult(ok=True, checked=3)
    result = audit.verify(db)
    assert (result.ok, result.checked, result.tenants) == (True, 6, 2)


def test_a_broken_chain_names_its_tenant(db: Session, engine: Engine) -> None:
    for tenant in TENANTS:
        audit.record(db, tenant_id=tenant, actor="a", action=audit.Action.LOGIN)
    db.commit()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("UPDATE audit_log SET actor = 'mallory' WHERE tenant_id = 'acme'"))
    db.expire_all()
    result = audit.verify(db)
    assert (result.ok, result.tenant_id) == (False, "acme")


def test_an_unknown_id_stays_unknown(
    plain: Session, two_tenants: dict[str, dict[str, int]], db: Session
) -> None:
    """Looking up the other tenant's row by primary key (a leaked or guessed id) finds nothing."""
    acme_device = db.scalar(select(Device.id).join(User).where(User.tenant_id == "acme"))
    assert isinstance(acme_device, uuid.UUID)
    bind_tenant(plain, "devleaps")
    assert plain.get(Device, acme_device) is None
