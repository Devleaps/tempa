"""Tenant lifecycle (TEMPA-055): create, suspend, reactivate, export and delete a tenant.

The installation's operators do all of it through `/v1/operator/...` (`routes/operator.py`); a tenant's
platform owner can export their own tenant (`GET /v1/tenant/export`). Work on another tenant than the
operator's own runs in a system context with its own reason (the call sites are listed in
`tests/test_rls.py`), except the export, which reads through a session bound to the exported tenant: row-level
security itself keeps every other tenant out of the file.

`TENANT_TABLES` is the one list of where a tenant's rows live. The export reads it parents first, the delete
walks it backwards (children first), and a test fails when a table exists that is in neither it nor
`GLOBAL_TABLES`, or when an exported table has a column nobody decided on.
"""

import base64
import json
import logging
import re
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import ColumnElement, Delete, Select, delete, func, select, text, update
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import (
    Account,
    Asset,
    Assignment,
    AuditForwarding,
    AuditLog,
    Base,
    BillingAccount,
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
    ExceptionRequest,
    GitConnection,
    Identity,
    Invitation,
    JoinRequest,
    KillListEntry,
    LibraryBlob,
    LibraryPack,
    LibraryPackVersion,
    LibrarySubscription,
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
)
from tempa_api.db.rls import system_context
from tempa_api.mail import MailError, MailTransport
from tempa_api.services import memberships as ms
from tempa_api.services.tenant_settings import Directory, Email
from tempa_api.services.tenant_status import ACTIVE, DELETING, SUSPENDED
from tempa_api.services.tree import ltree_path
from tempa_api.telemetry_store import StoreUnavailable
from tempa_api.tenancy import directories_of, home_tenant

log = logging.getLogger(__name__)

TENANT_ID = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
"""A tenant id: a DNS-label-like slug (it appears in node paths, URLs and ClickHouse filters)."""
RESERVED_IDS = frozenset({"admin", "api", "operator", "system", "tempa", "www"})


class LifecycleError(Exception):
    """A refused operator action; `status` is the HTTP status the API answers with."""

    status = 400


class NotFound(LifecycleError):
    status = 404


class Conflict(LifecycleError):
    status = 409


class Refused(LifecycleError):
    status = 400


# --- where a tenant's rows live ----------------------------------------------------------------------------


def _users_of(tenant: str) -> Select[uuid.UUID]:
    return select(User.id).where(User.tenant_id == tenant)


def _devices_of(tenant: str) -> Select[uuid.UUID]:
    return select(Device.id).where(Device.user_id.in_(_users_of(tenant)))


def _versions_of(tenant: str) -> Select[uuid.UUID]:
    return select(ConfigVersion.id).where(ConfigVersion.tenant_id == tenant)


@dataclass(frozen=True)
class TenantTable:
    """One table that holds a tenant's rows."""

    model: type[Base]
    rows_of: Callable[[str], ColumnElement[bool]]
    """The condition that selects the tenant's rows (row-level security selects the same; this says it)."""
    omit: Mapping[str, str] = field(default_factory=dict)
    """Columns the export leaves out, each with the reason: secrets, token hashes, bulky copies."""
    exported: bool = True
    why_not_exported: str = ""

    @property
    def name(self) -> str:
        return str(self.model.__tablename__)


TENANT_TABLES: tuple[TenantTable, ...] = (
    TenantTable(
        Tenant, lambda t: Tenant.id == t, omit={"status_reason": "the operators' note on a suspension"}
    ),
    TenantTable(Node, lambda t: Node.tenant_id == t),
    TenantTable(Repo, lambda t: Repo.tenant_id == t),
    TenantTable(User, lambda t: User.tenant_id == t),
    TenantTable(Member, lambda t: Member.user_id.in_(_users_of(t))),
    TenantTable(
        Invitation,
        lambda t: Invitation.tenant_id == t,
        omit={"token_hash": "a single-use secret's hash"},
    ),
    TenantTable(TenantDomain, lambda t: TenantDomain.tenant_id == t),
    TenantTable(JoinRequest, lambda t: JoinRequest.tenant_id == t),
    TenantTable(DirectoryRequest, lambda t: DirectoryRequest.tenant_id == t),
    TenantTable(Device, lambda t: Device.user_id.in_(_users_of(t))),
    TenantTable(
        RefreshToken,
        lambda t: RefreshToken.device_id.in_(_devices_of(t)),
        exported=False,
        why_not_exported="token hashes only; the devices are exported",
    ),
    # The config store (TEMPA-078): the blobs with their content (each file once, at most 2 MiB, zlib,
    # base64 in the file), since for a tenant without Git the store is the only copy of its config; then the
    # manifests.
    TenantTable(ConfigBlob, lambda t: ConfigBlob.tenant_id == t),
    TenantTable(ConfigBundle, lambda t: ConfigBundle.tenant_id == t),
    TenantTable(
        ConfigVersion,
        lambda t: ConfigVersion.tenant_id == t,
        omit={"snapshot": "the loaded model of the version's files (in config_bundles and config_blobs)"},
    ),
    # Drafts (TEMPA-084): their trees are in config_bundles and config_blobs above.
    TenantTable(ConfigDraft, lambda t: ConfigDraft.tenant_id == t),
    # Staged rollouts and kill switches (TEMPA-091): after the versions they name, so the delete removes
    # them first.
    TenantTable(ConfigRollout, lambda t: ConfigRollout.tenant_id == t),
    TenantTable(ConfigKillSwitch, lambda t: ConfigKillSwitch.tenant_id == t),
    # Draft approvals (TEMPA-088): after the drafts they name, so the delete removes them first.
    TenantTable(ConfigDraftApproval, lambda t: ConfigDraftApproval.tenant_id == t),
    # Exception requests (TEMPA-278): after the users and drafts they name, so the delete removes them first.
    TenantTable(ExceptionRequest, lambda t: ExceptionRequest.tenant_id == t),
    # Library pack subscriptions (TEMPA-118): after the drafts they name, so the delete removes them first.
    TenantTable(LibrarySubscription, lambda t: LibrarySubscription.tenant_id == t),
    # The config syncs and webhook deliveries (TEMPA-081).
    TenantTable(ConfigSyncRun, lambda t: ConfigSyncRun.tenant_id == t),
    # Config tokens for CI (TEMPA-083).
    TenantTable(
        ConfigToken,
        lambda t: ConfigToken.tenant_id == t,
        omit={"token_hash": "a token's hash (a credential)"},
    ),
    # Usage metering (TEMPA-072): the metered days (counts) and the decide calls per pseudonym behind them.
    TenantTable(UsageDaily, lambda t: UsageDaily.tenant_id == t),
    TenantTable(
        DecideTally,
        lambda t: DecideTally.tenant_id == t,
        exported=False,
        why_not_exported="decide calls per pseudonym, the metering's source; the metered days are exported",
    ),
    # Billing (TEMPA-073): the Stripe customer and subscription ids and the seats reported per month. The
    # delete leaves Stripe alone: cancel the subscription there first (the cloud module's billing docs).
    TenantTable(BillingAccount, lambda t: BillingAccount.tenant_id == t),
    TenantTable(BillingSeatReport, lambda t: BillingSeatReport.tenant_id == t),
    # Dunning notices and paid invoices (TEMPA-077).
    TenantTable(BillingNotice, lambda t: BillingNotice.tenant_id == t),
    TenantTable(BillingInvoice, lambda t: BillingInvoice.tenant_id == t),
    TenantTable(Asset, lambda t: Asset.tenant_id == t),
    TenantTable(Assignment, lambda t: Assignment.config_version_id.in_(_versions_of(t))),
    TenantTable(Profile, lambda t: Profile.user_id.in_(_users_of(t))),
    TenantTable(
        PolicyModule,
        lambda t: PolicyModule.tenant_id == t,
        exported=False,
        why_not_exported="build output (TEMPA-123), rebuilt from the policies in config_blobs",
    ),
    TenantTable(KillListEntry, lambda t: KillListEntry.tenant_id == t),
    TenantTable(
        DeviceAuthorization,
        lambda t: DeviceAuthorization.tenant_id == t,
        omit={
            "device_code_hash": "a secret's hash",
            "user_code": "a one-time sign-in code",
            "oidc_state": "a one-time sign-in secret",
            "oidc_nonce": "a one-time sign-in secret",
            "pkce_verifier": "a one-time sign-in secret",
        },
    ),
    TenantTable(
        TenantSecret,
        lambda t: TenantSecret.tenant_id == t,
        omit={
            "ciphertext": "the secret's encrypted value: never exported",
            "wrapped_key": "the secret's wrapped data key: never exported",
        },
    ),
    TenantTable(
        McpGrant,
        lambda t: McpGrant.tenant_id == t,
        omit={"code_hash": "a single-use code's hash", "code_challenge": "a one-time sign-in value"},
    ),
    TenantTable(
        McpRefreshToken,
        lambda t: McpRefreshToken.tenant_id == t,
        exported=False,
        why_not_exported="token hashes only; the MCP connections are exported",
    ),
    # Per-user sign-in to MCP servers (TEMPA-283): tempa-api's client registrations, then each person's
    # connection (never its tokens), then the connect flows in progress.
    TenantTable(
        McpOAuthClient,
        lambda t: McpOAuthClient.tenant_id == t,
        omit={
            "secret_ciphertext": "the client secret, encrypted: never exported",
            "secret_wrapped_key": "the client secret's wrapped data key: never exported",
        },
    ),
    TenantTable(
        McpUserConnection,
        lambda t: McpUserConnection.tenant_id == t,
        omit={
            "refresh_ciphertext": "a person's refresh token, encrypted: never exported",
            "refresh_wrapped_key": "its wrapped data key: never exported",
            "access_ciphertext": "a person's access token, encrypted: never exported",
            "access_wrapped_key": "its wrapped data key: never exported",
        },
    ),
    TenantTable(
        McpConnectState,
        lambda t: McpConnectState.tenant_id == t,
        exported=False,
        why_not_exported="connect flows in progress: one-time secrets that end within minutes",
    ),
    # Audit forwarding (TEMPA-133): the destination and how far delivery got; its secret is in tenant_secrets.
    TenantTable(AuditForwarding, lambda t: AuditForwarding.tenant_id == t),
    # Notifications (TEMPA-279): the outbox, the mails per person and their settings; after the users.
    TenantTable(NotificationEvent, lambda t: NotificationEvent.tenant_id == t),
    TenantTable(NotificationDelivery, lambda t: NotificationDelivery.tenant_id == t),
    TenantTable(NotificationSetting, lambda t: NotificationSetting.tenant_id == t),
    # The branding its partner set (#676): name, colours and the images (base64 in the file).
    TenantTable(TenantBranding, lambda t: TenantBranding.tenant_id == t),
    # Decision trails (#678): after the users, then their segments with the redacted transcript (gzip, base64
    # in the file), so a restore keeps the evidence and its hash chain. The export itself is audited.
    TenantTable(DecisionTrail, lambda t: DecisionTrail.tenant_id == t),
    TenantTable(DecisionTrailSegment, lambda t: DecisionTrailSegment.tenant_id == t),
    TenantTable(DecisionTrailSession, lambda t: DecisionTrailSession.tenant_id == t),
    TenantTable(DecisionTrailSessionPart, lambda t: DecisionTrailSessionPart.tenant_id == t),
    TenantTable(DecisionTrailCommit, lambda t: DecisionTrailCommit.tenant_id == t),
    TenantTable(DecisionTrailPullCommits, lambda t: DecisionTrailPullCommits.tenant_id == t),
    TenantTable(GitConnection, lambda t: GitConnection.tenant_id == t),
    TenantTable(TrailCheckRepo, lambda t: TrailCheckRepo.tenant_id == t),
    TenantTable(TrailCheckPull, lambda t: TrailCheckPull.tenant_id == t),
    TenantTable(TrailCheckResult, lambda t: TrailCheckResult.tenant_id == t),
    TenantTable(TrailDeclaration, lambda t: TrailDeclaration.tenant_id == t),
    TenantTable(AuditLog, lambda t: AuditLog.tenant_id == t),
)
"""Parents before children: the export's order. The delete runs it backwards."""

GLOBAL_TABLES: Mapping[str, str] = {
    "accounts": "the people behind the tenant's users: exported for them, deleted when no tenant is left",
    "identities": "logins of accounts, across tenants: never exported, deleted with an orphaned account",
    "telemetry_deletions": "the installation's pending telemetry store deletes, not tenant data",
    "email_logins": "e-mail sign-ins before a tenant is chosen: never exported, deleted a day after expiry",
    "user_sessions": "sessions of Tempa-issued sign-ins (TEMPA-229): ids only, deleted a day after they end",
    "spent_login_codes": "redeemed login codes (TEMPA-229): ids only, deleted a day after they expire",
    "mcp_clients": "MCP clients that registered themselves, for every tenant: not tenant data",
    # The starter library (TEMPA-117). Installation packs have no tenant. A partner's own packs (TEMPA-169)
    # go with the partner (`publisher` cascades on its deletion) and are in its export (`library`).
    "library_packs": "the library packs; a partner's own packs are exported and deleted with it",
    "library_blobs": "the library packs' file contents; with their pack",
    "library_pack_versions": "the library packs' versions; with their pack",
    "incidents": "the installation's status page incidents (TEMPA-131), about no tenant",
    "signups": "which account created which tenant through signup (TEMPA-105): never exported, deleted with "
    "the tenant",
    "billing_events": "Stripe webhook events by id (TEMPA-077): ids and outcomes, to refuse a redelivery",
    "funnel_daily": "funnel counts per day and step (TEMPA-108), about no tenant",
    "installation": "the installation's own random id for the status report (TEMPA-346), about no tenant",
}
"""Tables without a tenant, and what the lifecycle does with them."""

ACCOUNT_COLUMNS = ("id", "email", "name", "created_at")

TELEMETRY_NOTE = (
    "Telemetry is not part of the export: it stays in the telemetry store under its retention, and the "
    "tenant sees it as aggregated KPIs through the API only."
)


# --- create ------------------------------------------------------------------------------------------------


class NewTenant(BaseModel):
    """`POST /v1/operator/tenants`."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=63)
    name: str = Field(min_length=1, max_length=200)
    entra_tenant_ids: list[Directory] = Field(default_factory=list, max_length=20)
    """Entra directories whose sign-ins belong to the new tenant; none may belong to another tenant."""
    platform_owner: Email | None = None
    """The first platform owner's e-mail: invited as platform_owner of the tenant node (TEMPA-064)."""

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not TENANT_ID.match(value):
            raise ValueError(
                "a tenant id is lower-case letters, digits and hyphens, starting and ending with a letter or "
                "digit, at most 63 characters"
            )
        if value in RESERVED_IDS:
            raise ValueError(f"{value!r} is reserved")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("a tenant needs a name")
        return value


def now() -> datetime:
    return datetime.now(UTC)


def tenant_json(tenant: Tenant, settings: Settings) -> dict[str, Any]:
    """A tenant as operators see it (status reason included; no secrets, no config)."""
    return {
        "id": tenant.id,
        "name": tenant.name,
        "status": tenant.status,
        "status_reason": tenant.status_reason,
        "status_changed_at": tenant.status_changed_at.isoformat() if tenant.status_changed_at else None,
        "home": tenant.id == home_tenant(settings),
        "entra_tenant_ids": sorted(directories_of(tenant.platform_settings or {})),
        "created_at": tenant.created_at.isoformat() if tenant.created_at else None,
        # Partner tenants (TEMPA-168): a partner manages client tenants; a client names its partner.
        "kind": tenant.kind or "standard",
        "partner_id": tenant.partner_id,
        "suspended_by": tenant.suspended_by,
        # Who pays for it (TEMPA-170, TEMPA-253): itself, or its partner (wholesale).
        "billed_to": tenant.billed_to or "client",
    }


def list_tenants(session: Session) -> list[Tenant]:
    with system_context(session, "operator: list tenants"):
        return list(session.scalars(select(Tenant).order_by(Tenant.id)))


def get_tenant(session: Session, tenant_id: str) -> Tenant:
    with system_context(session, "operator: list tenants"):
        tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFound(f"no tenant {tenant_id!r}")
    return tenant


def claimed_directories(session: Session, settings: Settings) -> dict[str, str]:
    """Every Entra directory a tenant claims → that tenant; the installation's own directory is the home
    tenant's. Reads every tenant's settings: call it inside the caller's (operator) system context."""
    claimed: dict[str, str] = {}
    if settings.entra_tenant_id:
        claimed[settings.entra_tenant_id.lower()] = home_tenant(settings)
    for tenant_id, claims in session.execute(select(Tenant.id, Tenant.platform_settings)):
        for directory in directories_of(claims or {}):
            claimed.setdefault(directory, tenant_id)
    return claimed


def refuse_claimed(session: Session, settings: Settings, wanted: set[str], *, for_tenant: str) -> None:
    """Conflict when a directory in `wanted` belongs to another tenant than `for_tenant`: a directory routes
    its sign-ins to exactly one tenant (`tenancy.tenant_for_directory`)."""
    claimed = claimed_directories(session, settings)
    taken = sorted(d for d in wanted if claimed.get(d, for_tenant) != for_tenant)
    if taken:
        owners = ", ".join(f"{d} ({claimed[d]})" for d in taken)
        raise Conflict(f"Entra directory already belongs to another tenant: {owners}")


def refuse_taken_id(session: Session, tenant_id: str) -> None:
    """Conflict when a tenant has the id, or a deleted tenant's telemetry under it is still to be deleted.
    Sees every tenant: call it inside the caller's (reviewed) system context."""
    existing = session.get(Tenant, tenant_id)
    if existing is not None and existing.status == DELETING:
        raise Conflict(
            f"tenant {tenant_id!r} is being deleted: its id is free once the audit purge job has erased its "
            "audit log (python -m tempa_api.audit purge, daily)"
        )
    if existing is not None:
        raise Conflict(f"a tenant {tenant_id!r} exists already")
    pending = session.scalar(
        select(TelemetryDeletion.id).where(
            TelemetryDeletion.tenant_id == tenant_id, TelemetryDeletion.completed_at.is_(None)
        )
    )
    if pending is not None:
        raise Conflict(
            f"the telemetry of a deleted tenant {tenant_id!r} is still to be deleted; use another id or "
            "run the pending telemetry deletion first"
        )


def insert_tenant(
    session: Session, tenant_id: str, name: str, platform: dict[str, Any], *, partner_id: str | None = None
) -> tuple[Tenant, Node]:
    """A new, active tenant with its tenant node, so roles and invites have a place before the first config
    publish (which keeps it: the config's root node has the tenant's id). Inside the caller's system
    context."""
    tenant = Tenant(
        id=tenant_id,
        name=name,
        settings={},
        platform_settings=platform,
        status=ACTIVE,
        status_changed_at=now(),
        kind="standard",
        partner_id=partner_id,
    )
    session.add(tenant)
    session.flush()
    root = Node(tenant_id=tenant_id, key=tenant_id, kind="tenant", name=name, path=ltree_path([tenant_id]))
    session.add(root)
    session.flush()
    return tenant, root


def invite_owner(
    session: Session,
    settings: Settings,
    transport: MailTransport | None,
    root: Node,
    email: str,
    inviter: str,
    *,
    by: str,
) -> ms.Invited:
    """A pending invite to the new tenant's node as platform_owner (TEMPA-064's invites), from the operator
    or the partner admin (`by`: `operator` or `partner`, TEMPA-168), who holds no role in the tenant (so not
    `memberships.invite`, which checks the inviter's roles). Mailed when a transport is configured, else the
    accept link goes back to the inviter to share. Runs where the new tenant's rows can be written."""
    token = ms.new_token()
    invitation = Invitation(
        tenant_id=root.tenant_id,
        node_id=root.id,
        email=email,
        role="platform_owner",
        token_hash=ms.hash_token(token),
        status="pending",
        invited_by=inviter,
        expires_at=now() + timedelta(days=settings.invitation_ttl_days),
    )
    session.add(invitation)
    session.flush()
    link = ms.accept_link(settings, token)
    delivered = False
    if transport is not None:
        try:
            transport.send(ms.invite_mail(settings, invitation, root, link), settings.mail_from)
            delivered = True
        except MailError as exc:
            log.warning("invitation %s: the %s transport failed (%s)", invitation.id, transport.name, exc)
    audit.record(
        session,
        tenant_id=root.tenant_id,
        actor=inviter,
        action=audit.Action.MEMBER_INVITE,
        target=email,
        node=(root.key,),
        details={
            "role": "platform_owner",
            "invitation": str(invitation.id),
            "delivery": "mail" if delivered else "link",
            "expires_at": invitation.expires_at.isoformat(),
            f"by_{by}": True,
        },
    )
    return ms.Invited(invitation=invitation, accept_url=None if delivered else link, delivered=delivered)


# --- suspend and reactivate --------------------------------------------------------------------------------


def set_status(
    session: Session,
    settings: Settings,
    tenant_id: str,
    status: str,
    operator: str,
    reason: str | None = None,
) -> Tenant:
    """Suspend (`suspended`) or reactivate (`active`) a tenant, audited in both tenants. Commits.

    The home tenant is never suspended (its operators would lock themselves out). A tenant being deleted can
    only be deleted further. Setting the status it already has changes nothing and records nothing, except
    that suspending a tenant its partner suspended makes it the operator's suspension (TEMPA-168: the partner
    can then no longer lift it).
    """
    if status not in (ACTIVE, SUSPENDED):
        raise ValueError(status)
    home = home_tenant(settings)
    if tenant_id == home and status == SUSPENDED:
        raise Refused("the home tenant cannot be suspended")
    action = audit.Action.TENANT_SUSPEND if status == SUSPENDED else audit.Action.TENANT_REACTIVATE
    with system_context(session, "operator: change a tenant's status"):
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            raise NotFound(f"no tenant {tenant_id!r}")
        if tenant.status == DELETING:
            raise Conflict(f"tenant {tenant_id!r} is being deleted; finish the delete")
        if tenant.status == status and (status == ACTIVE or tenant.suspended_by == "operator"):
            return tenant
        tenant.status = status
        tenant.status_reason = reason if status == SUSPENDED else None
        tenant.suspended_by = "operator" if status == SUSPENDED else None
        tenant.status_changed_at = now()
        # The tenant's own log gets no reason: it may be the operator's internal note.
        audit.record(
            session, tenant_id=tenant_id, actor=operator, action=action, target=tenant_id, details={}
        )
    audit.record(
        session,
        tenant_id=home,
        actor=operator,
        action=action,
        target=tenant_id,
        details={"reason": reason} if reason and status == SUSPENDED else {},
    )
    session.commit()
    return tenant


# --- export ------------------------------------------------------------------------------------------------


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes | memoryview):
        # Only config and library blobs (zlib-compressed file contents); secrets' columns are never selected.
        return base64.b64encode(bytes(value)).decode()
    raise TypeError(f"cannot export {type(value).__name__}")


def _dump(value: Any) -> str:
    return json.dumps(value, default=_json_default, ensure_ascii=False, separators=(",", ":"))


def exported_columns(table: TenantTable) -> list[str]:
    return [c.name for c in table.model.__table__.columns if c.name not in table.omit]


CHUNK = 64 * 1024


def export_tenant(session: Session, tenant_id: str, exported_by: str) -> Iterator[bytes]:
    """All of the tenant's Postgres data as one JSON document, streamed in chunks.

    `session` must be bound to `tenant_id` (`bind_tenant`): row-level security then lets nothing of another
    tenant through, whatever the conditions say. Rows are read with a server-side cursor, a few hundred at a
    time, so a large tenant never sits in memory. Secrets are never exported, not even hashed.
    """
    buffer: list[str] = []
    size = 0

    def emit(text_: str) -> Iterator[bytes]:
        nonlocal size
        buffer.append(text_)
        size += len(text_)
        if size >= CHUNK:
            yield "".join(buffer).encode()
            buffer.clear()
            size = 0

    head = {
        "format": "tempa.tenant-export",
        "version": 1,
        "tenant": tenant_id,
        "exported_at": now(),
        "exported_by": exported_by,
        "telemetry": TELEMETRY_NOTE,
        "omitted": {
            t.name: dict(t.omit) if t.exported else t.why_not_exported
            for t in TENANT_TABLES
            if t.omit or not t.exported
        },
    }
    yield from emit(_dump(head)[:-1] + ',"tables":{')
    first_table = True
    for table in TENANT_TABLES:
        if not table.exported:
            continue
        columns = [table.model.__table__.c[name] for name in exported_columns(table)]
        statement = select(*columns).where(table.rows_of(tenant_id))
        yield from emit(("" if first_table else ",") + _dump(table.name) + ":[")
        yield from _rows(session, statement, emit)
        yield from emit("]")
        first_table = False
        if table.model is User:
            # The people behind the users: an account's e-mail and name (never its logins, `identities`).
            accounts = select(*(Account.__table__.c[c] for c in ACCOUNT_COLUMNS)).where(
                Account.id.in_(select(User.account_id).where(User.tenant_id == tenant_id))
            )
            yield from emit(',"accounts":[')
            yield from _rows(session, accounts, emit)
            yield from emit("]")
    # A partner's own library packs (TEMPA-169): global tables, the rows whose publisher is the tenant.
    yield from emit('},"library":{')
    for i, (name, statement) in enumerate(_library_rows(tenant_id)):
        yield from emit(("," if i else "") + _dump(name) + ":[")
        yield from _rows(session, statement, emit)
        yield from emit("]")
    yield from emit("}}")
    if buffer:
        yield "".join(buffer).encode()


def _library_rows(tenant_id: str) -> list[tuple[str, Select[Any]]]:
    """The library packs the tenant published as a partner (TEMPA-169), their versions and their files'
    contents (zlib, base64 in the file). Row-level security shows a bound session its own packs anyway; the
    publisher condition leaves out the public and partner packs it merely reads."""
    own = select(LibraryPack.id).where(LibraryPack.publisher == tenant_id)
    return [
        ("library_packs", select(*LibraryPack.__table__.c).where(LibraryPack.publisher == tenant_id)),
        (
            "library_pack_versions",
            select(*LibraryPackVersion.__table__.c).where(LibraryPackVersion.pack_id.in_(own)),
        ),
        ("library_blobs", select(*LibraryBlob.__table__.c).where(LibraryBlob.pack_id.in_(own))),
    ]


def _rows(
    session: Session, statement: Select[Any], emit: Callable[[str], Iterator[bytes]]
) -> Iterator[bytes]:
    first = True
    result = session.execute(statement.execution_options(yield_per=500))
    for row in result:
        yield from emit(("" if first else ",") + _dump(dict(row._mapping)))
        first = False


def record_export(
    session: Session, settings: Settings, tenant_id: str, actor: str, *, operator: bool
) -> None:
    """Audit an export in the exported tenant (and the operator's home tenant). Commits."""
    if operator:
        with system_context(session, "operator: export a tenant"):
            if session.get(Tenant, tenant_id) is None:
                raise NotFound(f"no tenant {tenant_id!r}")
            audit.record(
                session,
                tenant_id=tenant_id,
                actor=actor,
                action=audit.Action.TENANT_EXPORT,
                target=tenant_id,
                details={"by_operator": True},
            )
        audit.record(
            session,
            tenant_id=home_tenant(settings),
            actor=actor,
            action=audit.Action.TENANT_EXPORT,
            target=tenant_id,
        )
    else:
        audit.record(
            session, tenant_id=tenant_id, actor=actor, action=audit.Action.TENANT_EXPORT, target=tenant_id
        )
    session.commit()


# --- delete ------------------------------------------------------------------------------------------------


class TelemetryWriter(Protocol):
    """The telemetry store when it may delete (`telemetry_store.stores.deleter`)."""

    def delete_tenant(self, tenant: str) -> None:
        """Delete every telemetry row of the tenant (or raise `StoreUnavailable`)."""


@dataclass(frozen=True)
class Deleted:
    tenant_id: str
    rows: dict[str, int]
    """Rows deleted per table, accounts and identities included."""
    telemetry: str
    """`deleted` (the telemetry store accepted the deletes) or `pending` (no writer, or it failed: see the
    job)."""
    telemetry_job: uuid.UUID
    audit_log: str = "pending"
    """Always `pending`: the tenant's audit log and its `tenants` row (status `deleting`) are erased by the
    purge job (`python -m tempa_api.audit purge`, TEMPA-227), which tempa-api's database role cannot do."""


def _delete(session: Session, statement: Delete) -> int:
    result = session.execute(statement.execution_options(synchronize_session=False))
    return int(getattr(result, "rowcount", 0) or 0)


def _purge_rows(session: Session, tenant_id: str) -> dict[str, int]:
    """Delete every Postgres row of the tenant, children first, and the accounts only it used, except its
    audit log and its `tenants` row (status `deleting`): those are the purge job's (`purge_deleted_tenants`).
    Runs in the caller's system context."""
    rows: dict[str, int] = {}
    accounts = set(
        session.scalars(
            select(User.account_id).where(User.tenant_id == tenant_id, User.account_id.is_not(None))
        )
    )
    # The live version points at a config version: let go of it before the versions go.
    session.execute(update(Tenant).where(Tenant.id == tenant_id).values(live_config_version_id=None))
    for table in reversed(TENANT_TABLES):
        if table.model is AuditLog or table.model is Tenant:
            # The purge job erases the audit log, then the `tenants` row that says it is `deleting` (0053).
            continue
        rows[table.name] = _delete(session, delete(table.model).where(table.rows_of(tenant_id)))
        if table.model is User:
            orphans = (
                select(Account.id)
                .where(Account.id.in_(accounts))
                .where(~select(User.id).where(User.account_id == Account.id).exists())
            )
            orphan_ids = list(session.scalars(orphans))
            rows["identities"] = (
                session.scalar(
                    select(func.count()).select_from(Identity).where(Identity.account_id.in_(orphan_ids))
                )
                or 0
            )
            # Identities go with their account (ON DELETE CASCADE).
            rows["accounts"] = _delete(session, delete(Account).where(Account.id.in_(orphan_ids)))
    return rows


def delete_tenant(
    session: Session,
    settings: Settings,
    tenant_id: str,
    confirm: str | None,
    operator: str,
    writer: TelemetryWriter | None,
) -> Deleted:
    """Delete a suspended tenant and everything it left: its Postgres rows, the accounts and identities no
    other tenant uses, and its telemetry (now through `writer`, else a pending job). Its audit log and its
    `tenants` row (status `deleting`) are left to the purge job (`purge_deleted_tenants`), which runs as the
    schema owner: tempa-api's role cannot erase an audit log (TEMPA-227).

    Two transactions: the first marks the tenant `deleting` (every request of it is refused from then on),
    the second deletes. When the second fails the tenant stays `deleting` and the delete can be repeated.
    The record of the deletion stays in the operator's home tenant: the tenant id, the operator and the row
    counts, nothing personal.
    """
    home = home_tenant(settings)
    if tenant_id == home:
        raise Refused("the home tenant cannot be deleted")
    if confirm != tenant_id:
        raise Refused("confirm the delete with confirm=<tenant id>")
    with system_context(session, "operator: delete a tenant"):
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            raise NotFound(f"no tenant {tenant_id!r}")
        if tenant.status == ACTIVE:
            raise Conflict(f"suspend tenant {tenant_id!r} before deleting it")
        clients = session.scalar(
            select(func.count()).select_from(Tenant).where(Tenant.partner_id == tenant_id)
        )
        if clients:
            raise Conflict(
                f"tenant {tenant_id!r} is the partner of {clients} client tenant(s); detach them first "
                "(PATCH /v1/operator/tenants/<client>/partner with partner_id null)"
            )
        tenant.status = DELETING
        tenant.status_changed_at = now()
        session.commit()
    with system_context(session, "operator: delete a tenant"):
        rows = _purge_rows(session, tenant_id)
        job = TelemetryDeletion(tenant_id=tenant_id, requested_by=operator)
        session.add(job)
    audit.record(
        session,
        tenant_id=home,
        actor=operator,
        action=audit.Action.TENANT_DELETE,
        target=tenant_id,
        details={"rows": rows},
    )
    session.commit()
    done = run_telemetry_deletion(session, settings, job.id, writer, operator)
    return Deleted(tenant_id, rows, "deleted" if done else "pending", job.id)


def run_telemetry_deletion(
    session: Session, settings: Settings, job_id: uuid.UUID, writer: TelemetryWriter | None, actor: str
) -> bool:
    """Try one pending telemetry deletion; True when the telemetry store accepted it. Commits."""
    with system_context(session, "operator: telemetry deletions"):
        job = session.get(TelemetryDeletion, job_id)
        if job is None:
            raise NotFound(f"no telemetry deletion {job_id}")
        if job.completed_at is not None:
            return True
        if writer is None:
            job.last_error = "no telemetry writer configured (ClickHouse: TEMPA_CLICKHOUSE_WRITER_USER)"
            session.commit()
            return False
        job.attempts += 1
        try:
            writer.delete_tenant(job.tenant_id)
        except (StoreUnavailable, ValueError) as exc:
            log.warning("telemetry deletion of tenant %s failed: %s", job.tenant_id, type(exc).__name__)
            reason = str(exc) if isinstance(exc, StoreUnavailable) else f"{type(exc).__name__}: {exc}"
            job.last_error = reason[:500]
            session.commit()
            return False
        job.completed_at = now()
        job.last_error = None
        tenant_id = job.tenant_id
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor=actor,
        action=audit.Action.TELEMETRY_DELETE,
        target=tenant_id,
        details={"job": str(job_id)},
    )
    session.commit()
    return True


@dataclass(frozen=True)
class Purged:
    tenant_id: str
    audit_rows: int
    purged: bool
    """False when rows of the tenant are left (its delete did not finish): nothing of it was erased."""


AUDIT_PURGE_MIN_AGE = timedelta(hours=24)
"""How long a tenant is `deleting` before the purge job erases its audit log: time to notice a tenant that was
marked by mistake (or by a compromised tempa-api) while its log still exists."""


def purge_deleted_tenants(session: Session, *, home: str, min_age: timedelta) -> list[Purged]:
    """The purge job (TEMPA-227): erase the audit log and the `tenants` row of every tenant `deleting` for at
    least `min_age`, through `purge_deleted_tenants` (migration 0053), which only the schema owner may run.
    Records each erased tenant in the home tenant's log. Commits."""
    with system_context(session, "audit purge job: deleted tenants"):
        rows = session.execute(
            text("SELECT tenant, audit_rows, purged FROM purge_deleted_tenants(:age)"), {"age": min_age}
        ).all()
        results = [Purged(r.tenant, int(r.audit_rows), bool(r.purged)) for r in rows]
        for result in results:
            if result.purged:
                audit.record(
                    session,
                    tenant_id=home,
                    actor="tempa:audit-purge",
                    action=audit.Action.TENANT_AUDIT_PURGE,
                    target=result.tenant_id,
                    details={"audit_rows": result.audit_rows},
                )
    session.commit()
    return results


def telemetry_deletions(session: Session, *, pending_only: bool = False) -> list[TelemetryDeletion]:
    with system_context(session, "operator: telemetry deletions"):
        query = select(TelemetryDeletion).order_by(TelemetryDeletion.requested_at)
        if pending_only:
            query = query.where(TelemetryDeletion.completed_at.is_(None))
        return list(session.scalars(query))


def telemetry_deletion_json(job: TelemetryDeletion) -> dict[str, Any]:
    return {
        "id": str(job.id),
        "tenant": job.tenant_id,
        "requested_by": job.requested_by,
        "requested_at": job.requested_at.isoformat() if job.requested_at else None,
        "attempts": job.attempts,
        "last_error": job.last_error,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "status": "deleted" if job.completed_at else "pending",
    }
