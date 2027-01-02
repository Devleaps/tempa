"""Database tables (technical spec section 9)."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from tempa_api.db.types import Ltree

NODE_KINDS = ("tenant", "opco", "dept", "team", "project")
ROLES = (
    "platform_owner",
    "node_admin",
    "team_lead",
    "standards_owner",
    "auditor",
    "developer",
    "partner_admin",
)
MODES = ("locked", "extendable", "open")
ASSET_KINDS = ("standard", "skill", "command", "agent", "mcp", "bundle")
CONFIG_STATUSES = ("pending", "invalid", "valid", "live", "superseded")
MEMBER_SOURCES = ("config", "manual", "demo", "partner")
INVITATION_STATUSES = ("pending", "accepted", "revoked", "expired")
TENANT_STATUSES = ("active", "suspended", "deleting")
TENANT_KINDS = ("standard", "partner")
BILLED_TO = ("client", "partner")
"""Who pays for a partner's client (TEMPA-170)."""
SUSPENDERS = ("operator", "partner", "billing")
"""Who suspended a tenant: an operator, its partner (TEMPA-168), or billing after non-payment (TEMPA-077)."""
DIRECTORY_REQUEST_STATUSES = ("pending", "approved", "denied")
DOMAIN_STATUSES = ("pending", "verified", "lapsed")
JOIN_POLICIES = ("off", "join", "approval")
JOIN_REQUEST_STATUSES = ("pending", "approved", "denied", "joined")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _uuid() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB}


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint(_in("status", TENANT_STATUSES), name="tenant_status"),
        CheckConstraint(_in("kind", TENANT_KINDS), name="tenant_kind"),
        CheckConstraint(
            f"suspended_by IS NULL OR {_in('suspended_by', SUSPENDERS)}", name="tenant_suspended_by"
        ),
        CheckConstraint("partner_id IS NULL OR partner_id <> id", name="tenant_partner_not_self"),
        CheckConstraint(_in("billed_to", BILLED_TO), name="tenant_billed_to"),
        Index("ix_tenants_partner_id", "partner_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    """active, suspended (every request of the tenant refused, nothing lost) or deleting (TEMPA-055)."""
    status_reason: Mapped[str | None] = mapped_column(Text)
    """Why the operator suspended it; for operators, never shown to the tenant's users."""
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    suspended_by: Mapped[str | None] = mapped_column(String(16))
    """Who suspended it (TEMPA-168): `operator` or `partner`; a partner never lifts an operator's
    suspension."""
    kind: Mapped[str] = mapped_column(String(16), default="standard", server_default="standard")
    """`standard`, or `partner`: a tenant that creates and manages client tenants (TEMPA-168, set by
    operators)."""
    partner_id: Mapped[str | None] = mapped_column(ForeignKey("tenants.id", name="fk_tenants_partner"))
    """The partner that manages this tenant (TEMPA-168), one level: a client is never a partner itself."""
    billed_to: Mapped[str] = mapped_column(String(16), default="client", server_default="client")
    """TEMPA-170: who pays for a partner's client: `client` (itself, the default) or `partner` (wholesale, its
    seats rolled up into the partner's subscription). Set by the partner's admins."""
    plan: Mapped[str | None] = mapped_column(String(32))
    """A plan id of the plan catalogue (TEMPA-071), set by an operator or the tenant's partner; None is the
    catalogue's default plan (`services/plans.py`)."""
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """Keys the tenant's config repo owns, written by every publish (`services/tenant_settings.py`)."""
    platform_settings: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    """Keys the platform owns: config source, Entra directories, MCP urls, bootstrap admins, flags."""
    live_config_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("config_versions.id", use_alter=True, name="fk_tenants_live_config_version")
    )
    onboarding_dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When a platform owner put the first-run checklist away (TEMPA-106); None: it shows. The checklist's
    progress itself is derived, never stored (`services/onboarding.py`)."""
    onboarding_dismissed_by: Mapped[str | None] = mapped_column(Text)
    """Who dismissed it (the audit actor)."""
    created_at: Mapped[datetime] = _created()


class Node(Base):
    __tablename__ = "nodes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key"),
        CheckConstraint(_in("kind", NODE_KINDS), name="node_kind"),
        Index("ix_nodes_path", "path", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id"))
    key: Mapped[str] = mapped_column(String(128))
    """Natural id from the config repo, for example team-platform."""
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Ltree)
    created_at: Mapped[datetime] = _created()


class Repo(Base):
    __tablename__ = "repos"
    __table_args__ = (UniqueConstraint("tenant_id", "normalized_remote"),)

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    normalized_remote: Mapped[str] = mapped_column(Text)


class Account(Base):
    """A person across tenants (TEMPA-060). Global, no tenant column: row-level security lets a tenant read
    accounts of its own users only, and only the system context (sign-in) writes them (migration 0007)."""

    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = _uuid()
    email: Mapped[str] = mapped_column(Text)
    """Primary e-mail: the one the account was created with."""
    name: Mapped[str | None] = mapped_column(Text)
    signup_limit: Mapped[int | None] = mapped_column(Integer)
    """How many organisations this account may create through self-serve signup (TEMPA-105), set by an
    operator; None is the installation's `TEMPA_SIGNUP_TENANTS_PER_ACCOUNT`."""
    created_at: Mapped[datetime] = _created()


class Identity(Base):
    """One way an account signs in: a provider and the provider's stable subject for the person, for example
    `entra` + `<directory>/<oid>`. Global, and only the system context reaches it (migration 0007)."""

    __tablename__ = "identities"
    __table_args__ = (
        UniqueConstraint("provider", "subject"),
        Index("ix_identities_account_id", "account_id"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    """The e-mail the provider gave at the last sign-in, lower-cased."""
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    """True only while `email` is the address the provider verified when this identity was created: a later
    change of address at the provider is stored unverified, so it never becomes a linking anchor."""
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class UserSession(Base):
    """One sign-in with Tempa-issued tokens (TEMPA-229, `services/user_sessions.py`): global, system only."""

    __tablename__ = "user_sessions"

    sid: Mapped[str] = mapped_column(String(64), primary_key=True)
    """The `sid` claim of the session's access and refresh tokens."""
    refresh_jti: Mapped[str | None] = mapped_column(String(64))
    """The session's current refresh token; an older one revokes the session."""
    previous_refresh_jti: Mapped[str | None] = mapped_column(String(64))
    """The refresh token the last rotation replaced: answered with the current one for a short grace window
    after `rotated_at` (parallel refreshes of one browser), reuse after it (migration 0061)."""
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = _created()


class SpentLoginCode(Base):
    """A login code that was redeemed (TEMPA-229): it works once, on every replica. Global, system only."""

    __tablename__ = "spent_login_codes"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EmailLogin(Base):
    """One requested e-mail sign-in (TEMPA-063): a one-time link and code, both stored hashed. Single use
    across replicas: redeeming locks the row and sets `used_at`. Global and system-only (migration 0013):
    nobody is signed in to a tenant yet. Rows are deleted a day after they expire."""

    __tablename__ = "email_logins"
    __table_args__ = (Index("ix_email_logins_email_hash", "email_hash", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid()
    email_hash: Mapped[str] = mapped_column(String(64))
    """HMAC of the normalised address: counts wrong codes per address without keeping strangers' addresses."""
    email: Mapped[str | None] = mapped_column(Text)
    """The normalised address, only when a mail was sent to it (the address can reach a tenant)."""
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    """SHA-256 of the link's token."""
    code_hash: Mapped[str] = mapped_column(String(64))
    """HMAC of the row id and the 6-digit code."""
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """Wrong codes entered; the code (and the link) lock at 5."""
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class User(Base):
    """A person's membership in one tenant (roles in `members`), linked to their account."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "subject"),
        UniqueConstraint("tenant_id", "account_id"),
        Index("ix_users_account_id", "account_id"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    account_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("accounts.id"))
    """The person (TEMPA-060). Nullable for one release: sign-in always sets it, and a user that the previous
    release creates during a rolling deploy is adopted at its next sign-in. Required in a later migration."""
    subject: Mapped[str] = mapped_column(Text)
    """Legacy per-tenant subject (Entra oid, `demo:<id>`, `devtools:<email>`). Sign-in goes through
    `identities` now; still written so the previous release keeps working; dropped in a later one."""
    email: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    default_node_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id", ondelete="SET NULL"))
    pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """Not admitted yet (TEMPA-216): signed in through a domain join that waits for approval, or through an
    invite link they have not accepted. Refused on every route until they get a role (`add_manual` clears it).
    NULL: admitted."""
    created_at: Mapped[datetime] = _created()


class Member(Base):
    """A role on a node. The same role can come from both sources at once (TEMPA-064, migration 0009):
    the config/Entra sync owns the `config` rows, admins the `manual` ones, and neither touches the other."""

    __tablename__ = "members"
    __table_args__ = (
        CheckConstraint(_in("role", ROLES), name="member_role"),
        CheckConstraint(_in("source", MEMBER_SOURCES), name="member_source"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True, default="config")
    """Where the binding comes from: config (Entra group in node.yaml, replaced at every Entra login) or
    manual (granted in Tempa, directly or by an accepted invite), or demo (dev-only demo users, TEMPA-040), or
    partner (the tenant's partner gave one of its own people the role, TEMPA-168)."""


class Invitation(Base):
    """An invite to a node with a role (TEMPA-064). The token is single use and stored as its SHA-256 only;
    accepting it (or a sign-in with the verified e-mail) grants the role as a manual membership."""

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint(_in("role", ROLES), name="invitation_role"),
        CheckConstraint(_in("status", INVITATION_STATUSES), name="invitation_status"),
        Index("ix_invitations_tenant_email", "tenant_id", "email"),
        Index("ix_invitations_node_id", "node_id"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(Text)
    """Lower-cased."""
    role: Mapped[str] = mapped_column(String(32))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    """pending until accepted or revoked; `expired` is written when an expired invite is used or replaced (a
    pending invite past `expires_at` counts as expired everywhere)."""
    invited_by: Mapped[str] = mapped_column(Text)
    """The inviting admin as the audit log knows them (their e-mail)."""
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class TenantDomain(Base):
    """An e-mail domain a tenant claims (TEMPA-065), verified by a DNS TXT record with its token. Verified by
    at most one tenant (a partial unique index across tenants, migration 0012); claims may be pending in
    several. Its join policy says what a sign-in with a provider-verified address at the domain does."""

    __tablename__ = "tenant_domains"
    __table_args__ = (
        UniqueConstraint("tenant_id", "domain"),
        CheckConstraint(_in("status", DOMAIN_STATUSES), name="tenant_domain_status"),
        CheckConstraint(_in("join_policy", JOIN_POLICIES), name="tenant_domain_join_policy"),
        Index(
            "uq_tenant_domains_verified",
            "domain",
            unique=True,
            postgresql_where=text("status = 'verified'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    domain: Mapped[str] = mapped_column(String(253))
    """Lower-case, IDNA (punycode) form, without a trailing dot."""
    token: Mapped[str] = mapped_column(String(64))
    """The value to publish (`tempa-verification=<token>`): public once in DNS, so stored as is."""
    status: Mapped[str] = mapped_column(String(16), default="pending")
    """pending until the TXT record matches; verified; lapsed when a recheck no longer finds it."""
    join_policy: Mapped[str] = mapped_column(String(16), default="off", server_default="off")
    default_node_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id", ondelete="SET NULL"))
    """The node people joining through the domain get `developer` on (policy join or approval)."""
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When a check last found the record (the first verification, then every successful recheck)."""
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    check_error: Mapped[str | None] = mapped_column(Text)
    """Why the last check did not find the record, or None when it did."""
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class DirectoryRequest(Base):
    """An Entra directory a partner asked for one of its client tenants (TEMPA-168). Directories route
    sign-ins to tenants, so only operators assign them: an operator approves (the directory joins the client's
    `entra_tenant_ids`) or denies the request. A tenant table of the client."""

    __tablename__ = "directory_requests"
    __table_args__ = (
        CheckConstraint(_in("status", DIRECTORY_REQUEST_STATUSES), name="directory_request_status"),
        Index(
            "uq_directory_requests_pending",
            "tenant_id",
            "directory",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    """The client tenant the directory is for."""
    partner_id: Mapped[str] = mapped_column(String(64))
    """The partner that asked (no foreign key: the record stays when the client is detached)."""
    directory: Mapped[str] = mapped_column(String(64))
    """The Entra directory (tenant) id, lower-case."""
    status: Mapped[str] = mapped_column(String(16), default="pending")
    requested_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    decided_by: Mapped[str | None] = mapped_column(Text)
    """The operator who approved or denied it."""
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    """Why an operator denied it (shown to the partner)."""


class JoinRequest(Base):
    """What a domain join did for one person in one tenant (TEMPA-065): `joined` (policy join), or a request
    the admins approve or deny (policy approval). At most one per user, so a revoked or denied join is never
    repeated by the next sign-in."""

    __tablename__ = "join_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id"),
        CheckConstraint(_in("status", JOIN_REQUEST_STATUSES), name="join_request_status"),
        Index("ix_join_requests_node_id", "node_id"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    domain_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tenant_domains.id", ondelete="SET NULL"))
    email: Mapped[str] = mapped_column(Text)
    """The provider-verified address the join is for, lower-cased."""
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    """Where the person gets `developer`: the domain's default node when the join happened."""
    status: Mapped[str] = mapped_column(String(16), default="pending")
    decided_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class Device(Base):
    """One login of a device: the result of one `tempa login`. Which logins are the same device:
    `services/devices.py`."""

    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = _uuid()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str | None] = mapped_column(Text)
    cli_version: Mapped[str | None] = mapped_column(String(32))
    harness: Mapped[str | None] = mapped_column(String(32))
    harness_version: Mapped[str | None] = mapped_column(String(32))
    os: Mapped[str | None] = mapped_column(String(64))
    profile_version: Mapped[str | None] = mapped_column(String(64))
    cache_age_seconds: Mapped[int | None] = mapped_column(Integer)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    login_provider: Mapped[str | None] = mapped_column(String(32))
    """The login that connected the device (TEMPA-067): checked against the tenant's login policy at every
    refresh. None for a device from before (its provider counts as allowed, its MFA as not proven)."""
    login_mfa: Mapped[bool | None] = mapped_column(Boolean)
    """That login's provider proved multi-factor authentication (TEMPA-067)."""
    account_kind: Mapped[str | None] = mapped_column(String(32))
    """The kind of Claude account the device's last session used (TEMPA-132): api_key, cloud,
    team_or_enterprise, personal or unknown. Never which account."""
    account_signal: Mapped[str | None] = mapped_column(String(32))
    """What the CLI based the kind on (cloud_env, auth_status, managed_org, subscription, ...)."""
    training_attested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When the developer attested that model training is off (`tempa attest --no-training`); None if not."""
    training_attested_cli: Mapped[str | None] = mapped_column(String(32))
    """The CLI version that recorded the attestation."""
    installation_id: Mapped[uuid.UUID | None] = mapped_column()
    """The random ID the CLI made for its installation on the machine; None from an older CLI. The client
    chooses it: it groups and replaces logins of the same user, and never proves who or what is calling."""
    created_at: Mapped[datetime] = _created()


class ConfigBlob(Base):
    """One file's content in a tenant's config store (TEMPA-078), by its sha256: stored once per tenant
    however many bundles have it, compressed. Never shared across tenants (no hash oracle between them)."""

    __tablename__ = "config_blobs"
    __table_args__ = (CheckConstraint(_in("compression", ("zlib",)), name="config_blob_compression"),)

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    hash: Mapped[str] = mapped_column(String(71), primary_key=True)
    """`sha256:<hex>` of the file's raw bytes."""
    size: Mapped[int] = mapped_column(BigInteger)
    """Raw (uncompressed) bytes."""
    compression: Mapped[str] = mapped_column(String(8), default="zlib")
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    """The compressed bytes; deferred so listing never loads them."""
    created_at: Mapped[datetime] = _created()


class ConfigBundle(Base):
    """A config tree in a tenant's config store (TEMPA-078): its manifest, path → {blob, mode}. The id is the
    sha256 of the canonical manifest, so the same tree has the same id whatever source brought it in."""

    __tablename__ = "config_bundles"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(71), primary_key=True)
    """`sha256:<hex>` of the canonical manifest (`services/config_store.py`)."""
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """`{path: {"blob": "sha256:…", "mode": "100644" | "100755"}}`."""
    file_count: Mapped[int] = mapped_column(Integer)
    total_size: Mapped[int] = mapped_column(BigInteger)
    """Raw bytes of all files."""
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


CONFIG_SOURCES = ("github", "git", "upload", "ui", "mcp", "import")
"""`git`: any Git URL through the system git (TEMPA-079, migration 0020)."""


def _source_ref_default(context: Any) -> str | None:
    """A version created without `source_ref` (code that predates TEMPA-078) is a GitHub one: its git key."""
    value = context.get_current_parameters().get("git_sha")
    return str(value) if value is not None else None


class ConfigVersion(Base):
    """A config version, whatever brought it in (TEMPA-078): `source` and `source_ref` say where it came from,
    `bundle_id` is its tree in the config store, `snapshot` the loaded model profiles resolve from."""

    __tablename__ = "config_versions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "git_sha"),
        UniqueConstraint("tenant_id", "source", "source_ref", name="uq_config_versions_source_ref"),
        CheckConstraint(_in("status", CONFIG_STATUSES), name="config_status"),
        CheckConstraint(_in("source", CONFIG_SOURCES), name="config_version_source"),
        CheckConstraint("source <> 'github' OR git_sha IS NOT NULL", name="config_version_git_sha"),
        ForeignKeyConstraint(
            ["tenant_id", "bundle_id"],
            ["config_bundles.tenant_id", "config_bundles.id"],
            name="fk_config_versions_bundle",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    git_sha: Mapped[str | None] = mapped_column(String(64))
    """GitHub versions only: the config repo's sha, plus `+<overlay short sha>` with an overlay."""
    source: Mapped[str] = mapped_column(String(16), default="github", server_default="github")
    """github, git, upload, ui, mcp or import."""
    source_ref: Mapped[str] = mapped_column(String(64), default=_source_ref_default)
    """The version's name in its source, and how people and profiles refer to it: the git key for GitHub
    (equal to `git_sha`), the upload, draft or import id for the others. Unique per tenant and source."""
    bundle_id: Mapped[str | None] = mapped_column(String(71))
    """The version's tree in the config store; null for versions ingested before the store existed."""
    created_by: Mapped[str | None] = mapped_column(Text)
    """Who brought it in (the pusher as `github:<name>`, `tempa:catch-up`, a person's e-mail)."""
    status: Mapped[str] = mapped_column(String(16), default="pending")
    errors: Mapped[list[Any]] = mapped_column(default=list)
    snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    """The loaded config model, so profiles resolve without going back to git."""
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


DRAFT_STATUSES = ("open", "published", "discarded")


class ConfigDraft(Base):
    """A change to a tenant's config that is not live yet (TEMPA-084): a working tree in the config store on
    top of a base version, edited file by file, diffed, previewed and published as a `ui` or `mcp` version."""

    __tablename__ = "config_drafts"
    __table_args__ = (
        CheckConstraint(_in("status", DRAFT_STATUSES), name="config_draft_status"),
        Index("ix_config_drafts_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    title: Mapped[str] = mapped_column(Text)
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_versions.id"))
    """The version the draft started from (or was rebased on); None for a tenant without any version."""
    bundle_id: Mapped[str] = mapped_column(String(71))
    """The working tree in the config store. No foreign key: garbage collection keeps the bundles of open
    drafts, and a discarded draft's tree may go."""
    revision: Mapped[int] = mapped_column(Integer, default=1)
    """Bumped by every change; a request that names an older revision is refused (optimistic concurrency)."""
    status: Mapped[str] = mapped_column(String(16), default="open")
    valid: Mapped[bool] = mapped_column(Boolean, default=False)
    issues: Mapped[list[Any]] = mapped_column(default=list)
    """The validator's issues for the working tree, as of the last change."""
    published_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_versions.id"))
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    """Where the working tree came from when it was not the base's (TEMPA-082): `{"source": "upload",
    "filename", "sha256", "size", "format", "stripped"}` for an uploaded package; `{"source": "pack", "kind":
    "subscribe" | "update" | "unsubscribe", "pack", "version"}` for a library pack subscription (TEMPA-118);
    None for a draft started from a version. An upload draft is published as an `upload` version."""
    description: Mapped[str | None] = mapped_column(Text)
    """What the draft is for beyond its title, such as a pack update's changelog (TEMPA-118)."""
    created_by: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[str | None] = mapped_column(Text)
    editors: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    """Everyone who made or changed the draft, its author first (TEMPA-088): none of them may approve it."""
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class ConfigDraftApproval(Base):
    """An approval of one revision of a draft (TEMPA-088): a later change makes it stale, a withdrawal
    ends it. At most one live approval per draft, revision and approver."""

    __tablename__ = "config_draft_approvals"
    __table_args__ = (
        Index("ix_config_draft_approvals_draft", "tenant_id", "draft_id"),
        Index(
            "uq_config_draft_approvals_live",
            "draft_id",
            "revision",
            "approver",
            unique=True,
            postgresql_where=text("withdrawn_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    draft_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_drafts.id"))
    revision: Mapped[int] = mapped_column(Integer)
    approver: Mapped[str] = mapped_column(Text)
    """The approver as the audit log names them (their e-mail)."""
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


EXCEPTION_REQUEST_STATUSES = ("open", "drafted", "declined", "withdrawn")


class ExceptionRequest(Base):
    """A developer's request for an exception from one of their denied tool calls (TEMPA-278): the decision as
    the decision log has it (no command), their reason and proposed command, and how it ended. At most one
    open request per requester, rule and node."""

    __tablename__ = "exception_requests"
    __table_args__ = (
        CheckConstraint(_in("status", EXCEPTION_REQUEST_STATUSES), name="ck_exception_requests_status"),
        Index("ix_exception_requests_tenant", "tenant_id", "status", "created_at"),
        Index("ix_exception_requests_requester", "requester_id", "created_at"),
        Index(
            "uq_exception_requests_open",
            "tenant_id",
            "requester_id",
            "rule_key",
            "node",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    requester_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    decision_id: Mapped[str] = mapped_column(String(64))
    """The decision's id in the decision log (My decisions)."""
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    tool: Mapped[str] = mapped_column(Text)
    verdict: Mapped[str] = mapped_column(Text)
    """deny or ask, as Tempa decided the call."""
    policy_ids: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    rule_key: Mapped[str] = mapped_column(Text)
    """The tool and the policy ids that decided it: what an exception would waive (the dedupe key)."""
    node: Mapped[str] = mapped_column(Text)
    """The requester's node when the call was decided (its id)."""
    team: Mapped[str | None] = mapped_column(Text)
    harness: Mapped[str | None] = mapped_column(Text)
    session_id: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    command: Mapped[str | None] = mapped_column(Text)
    """The command the requester proposes to allow: their own input, checked like an exception's command."""
    status: Mapped[str] = mapped_column(Text, default="open", server_default="open")
    decided_by: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decline_reason: Mapped[str | None] = mapped_column(Text)
    draft_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_drafts.id"))
    draft_node: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


ROLLOUT_STATUSES = ("active", "promoted", "aborted")


class ConfigRollout(Base):
    """A staged rollout (TEMPA-091): a validated version (status `valid`, not live) that the canary `nodes`
    and their subtrees get first, until it is promoted to everyone or aborted. One active rollout per
    tenant."""

    __tablename__ = "config_rollouts"
    __table_args__ = (
        CheckConstraint(_in("status", ROLLOUT_STATUSES), name="config_rollout_status"),
        Index("ix_config_rollouts_tenant", "tenant_id", "created_at"),
        Index(
            "uq_config_rollouts_active",
            "tenant_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_versions.id"))
    """The staged version."""
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_versions.id"))
    """The live version when the rollout started (what every other node keeps)."""
    nodes: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    """The canary node ids; each gets the staged version with its whole subtree."""
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_by: Mapped[str | None] = mapped_column(Text)
    end_reason: Mapped[str | None] = mapped_column(Text)
    """Why it was aborted (a person's reason, or the version that went live instead)."""


KILL_SWITCH_MODES = ("last_good", "minimal")


class ConfigKillSwitch(Base):
    """A kill switch (TEMPA-091): the tenant (`node` None) or a node with its subtree gets the last known
    good version (`last_good`, `fallback_version_id`) or a safe minimal profile (`minimal`) instead of what
    the config says, until it is released. Profiles stay signed: a switch changes what is signed, never
    whether."""

    __tablename__ = "config_kill_switches"
    __table_args__ = (
        CheckConstraint(_in("mode", KILL_SWITCH_MODES), name="config_kill_switch_mode"),
        CheckConstraint(
            "mode <> 'last_good' OR fallback_version_id IS NOT NULL", name="config_kill_switch_fallback"
        ),
        Index("ix_config_kill_switches_tenant", "tenant_id", "created_at"),
        Index(
            "uq_config_kill_switches_engaged",
            "tenant_id",
            text("coalesce(node, '')"),
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    node: Mapped[str | None] = mapped_column(String(128))
    """The node id it covers with its subtree; None: the whole tenant."""
    mode: Mapped[str] = mapped_column(String(16))
    fallback_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_versions.id"))
    reason: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by: Mapped[str | None] = mapped_column(Text)


SYNC_TRIGGERS = ("catch_up", "webhook", "manual")
SYNC_OUTCOMES = ("queued", "ingested", "up_to_date", "skipped", "ignored", "error")


class ConfigSyncRun(Base):
    """One sync of a tenant's config source (TEMPA-081): a "sync now" or a push webhook delivery (queued, then
    finished by the sync), or a catch-up poll that made a version or failed. A webhook's delivery id is unique
    per tenant, so a redelivery makes no second sync."""

    __tablename__ = "config_sync_runs"
    __table_args__ = (
        CheckConstraint(_in("trigger", SYNC_TRIGGERS), name="config_sync_run_trigger"),
        CheckConstraint(_in("outcome", SYNC_OUTCOMES), name="config_sync_run_outcome"),
        Index("ix_config_sync_runs_tenant", "tenant_id", "created_at"),
        Index(
            "uq_config_sync_runs_delivery",
            "tenant_id",
            "delivery_id",
            unique=True,
            postgresql_where=text("delivery_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    trigger: Mapped[str] = mapped_column(String(16))
    sender: Mapped[str | None] = mapped_column(String(16))
    """For a webhook: who sent it (github, gitlab, bitbucket, azure, git)."""
    delivery_id: Mapped[str | None] = mapped_column(String(200))
    ref: Mapped[str | None] = mapped_column(Text)
    """For a webhook: the pushed ref(s), as the payload names them."""
    outcome: Mapped[str] = mapped_column(String(16))
    version: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str | None] = mapped_column(Text)
    replica: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConfigToken(Base):
    """A tenant's token for CI (TEMPA-083): it may only read, draft and publish the config of its own tenant.
    Only its SHA-256 is kept; it expires and can be revoked."""

    __tablename__ = "config_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_config_tokens_hash"),
        Index("ix_config_tokens_tenant", "tenant_id", "created_at"),
        Index(
            "uq_config_tokens_name",
            "tenant_id",
            "name",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64))
    prefix: Mapped[str] = mapped_column(String(32))
    """The token's first characters, to recognise it in a list (never enough to use it)."""
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(Text)


USAGE_METRICS = ("active_developers", "active_developers_month", "telemetry_events", "decide_calls")
"""What the metering counts per tenant and day (TEMPA-072, docs/metering.md)."""


class UsageDaily(Base):
    """A tenant's metered usage on one day (UTC): one row per metric, recomputed from the sources by the
    metering job, so running a day again replaces its rows instead of adding to them (TEMPA-072). Counts
    only: no person, no price, no plan."""

    __tablename__ = "usage_daily"
    __table_args__ = (
        CheckConstraint(_in("metric", USAGE_METRICS), name="usage_daily_metric"),
        Index("ix_usage_daily_day", "day"),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    metric: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[int] = mapped_column(BigInteger)
    computed_at: Mapped[datetime] = _created()


class DecideTally(Base):
    """`POST /v1/decide` calls per tenant, day (UTC) and person (TEMPA-072): the only record of them, which
    the metering job reads. The person is the telemetry pseudonym (`tempa.user`), never a name or an
    address."""

    __tablename__ = "decide_tally"
    __table_args__ = (Index("ix_decide_tally_day", "day"),)

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    user_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    calls: Mapped[int] = mapped_column(BigInteger, default=0)


DUNNING_STATES = ("ok", "past_due", "final_notice", "suspended")


class BillingAccount(Base):
    """A tenant's billing through Stripe (TEMPA-073, documented with the cloud module): its Stripe customer
    and the subscription as tempa-api last saw it. Stripe owns the subscription; this row is the copy the API
    answers from and the plan billing put the tenant on (`plan`), so a cancellation only undoes what billing
    did."""

    __tablename__ = "billing_accounts"
    __table_args__ = (
        Index(
            "ux_billing_accounts_customer",
            "stripe_customer_id",
            unique=True,
            postgresql_where=text("stripe_customer_id IS NOT NULL"),
        ),
        Index(
            "ux_billing_accounts_subscription",
            "subscription_id",
            unique=True,
            postgresql_where=text("subscription_id IS NOT NULL"),
        ),
        CheckConstraint(_in("dunning_state", DUNNING_STATES), name="billing_account_dunning_state"),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255))
    subscription_id: Mapped[str | None] = mapped_column(String(255))
    subscription_status: Mapped[str | None] = mapped_column(String(32))
    """Stripe's status (`active`, `trialing`, `past_due`, `canceled`, ...): Stripe owns the values."""
    plan: Mapped[str | None] = mapped_column(String(32))
    """The catalogue plan the subscription's price is (None: a price the catalogue does not name)."""
    price: Mapped[str | None] = mapped_column(String(255))
    """The subscription's price: the catalogue key it matched (lookup key or id)."""
    interval: Mapped[str | None] = mapped_column(String(8))
    seats: Mapped[int | None] = mapped_column(Integer)
    """The quantity Stripe bills (the last reported seats)."""
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    dunning_state: Mapped[str] = mapped_column(String(16), default="ok", server_default="ok")
    """TEMPA-077: `ok`, `past_due` (a payment failed), `final_notice` (the grace period ends soon) or
    `suspended` (suspended after non-payment, only when the installation turned that on)."""
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When the first unpaid payment failed; the grace period counts from here."""
    failed_payments: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """Failed payment attempts since the last paid invoice."""
    trial_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """TEMPA-074: when the subscription's free trial ends (None: no trial)."""
    trial_used: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    """Whether the tenant had its one trial."""
    pending_plan: Mapped[str | None] = mapped_column(String(32))
    """A downgrade to apply at `pending_at` (the paid period's end)."""
    pending_interval: Mapped[str | None] = mapped_column(String(8))
    pending_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """After the subscription ended: the plan stays until then (the plan's `cancel_grace_days`)."""
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


BILLING_EVENT_OUTCOMES = ("received", "applied", "ignored", "failed")


class BillingEvent(Base):
    """A Stripe webhook event tempa-api received (TEMPA-077), by Stripe's event id: an event is processed once
    however often Stripe delivers it. Global and system-only (migration 0037): the tenant is known only after
    the event is read, and an unknown customer's event has none. Ids, type and outcome only, no payload."""

    __tablename__ = "billing_events"
    __table_args__ = (
        CheckConstraint(_in("outcome", BILLING_EVENT_OUTCOMES), name="billing_event_outcome"),
        Index("ix_billing_events_tenant_id", "tenant_id"),
    )

    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    type: Mapped[str] = mapped_column(String(100))
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    """The tenant of the event's Stripe customer; no foreign key, the record outlives a deleted tenant."""
    livemode: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    outcome: Mapped[str] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    received_at: Mapped[datetime] = _created()
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


BILLING_NOTICE_KINDS = ("payment_failed", "final_notice", "suspended", "payment_recovered")


class BillingNotice(Base):
    """A dunning step's notice (TEMPA-077): shown to the tenant's platform owners in the Billing card, and an
    e-mail draft an operator sends; Tempa never sends it. One per kind and invoice (or per dunning round)."""

    __tablename__ = "billing_notices"
    __table_args__ = (
        CheckConstraint(_in("kind", BILLING_NOTICE_KINDS), name="billing_notice_kind"),
        Index("ux_billing_notices_once", "tenant_id", "kind", "reference", unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(32))
    reference: Mapped[str] = mapped_column(String(255))
    """What the notice is about: the invoice id, or the dunning round (`past_due_since`)."""
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class BillingInvoice(Base):
    """A paid Stripe invoice of the tenant (TEMPA-077): the revenue in the operators' cost console
    (TEMPA-076). Amounts in the currency's minor units; `revenue` is the total excluding tax."""

    __tablename__ = "billing_invoices"
    __table_args__ = (Index("ix_billing_invoices_paid_at", "paid_at"),)

    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    subscription_id: Mapped[str | None] = mapped_column(String(255))
    currency: Mapped[str] = mapped_column(String(8))
    amount_paid: Mapped[int] = mapped_column(BigInteger)
    revenue: Mapped[int] = mapped_column(BigInteger)
    tax: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


SEAT_REPORT_STATUSES = ("pending", "reported", "failed")


class BillingSeatReport(Base):
    """One month's seats reported to Stripe for a tenant (TEMPA-073): the month's distinct active developers
    from the metering, and the quantity billed (at least the plan's minimum). One row per tenant and month, so
    the job reports a month once, however often it runs and on however many replicas."""

    __tablename__ = "billing_seat_reports"
    __table_args__ = (
        CheckConstraint(_in("status", SEAT_REPORT_STATUSES), name="billing_seat_report_status"),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    """The month's 1st."""
    active_developers: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    subscription_id: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    claimed_at: Mapped[datetime] = _created()
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    """A partner's report (TEMPA-170): its own and each wholesale client's active developers (counts)."""


SUBSCRIPTION_STATUSES = ("pending", "active", "unsubscribing", "ended")


class LibrarySubscription(Base):
    """A tenant's subscription to a library pack on a node, pinned to a version (TEMPA-118). The pack is in
    the tenant's config (`packs/<id>/`, through a draft); this row is the intent: the node, who, whether new
    versions come as proposals, and the drafts that subscribe, unsubscribe or propose an update. `status`
    follows the live config: `pending` until the subscribing draft is live, `active` while the config has the
    pack, `unsubscribing` while the draft that removes it is open, `ended` once it is gone."""

    __tablename__ = "library_subscriptions"
    __table_args__ = (
        CheckConstraint(_in("status", SUBSCRIPTION_STATUSES), name="library_subscription_status"),
        Index("ix_library_subscriptions_tenant", "tenant_id", "status"),
        Index(
            "uq_library_subscriptions_pack",
            "tenant_id",
            "pack_id",
            unique=True,
            postgresql_where=text("status <> 'ended'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    node_id: Mapped[str] = mapped_column(String(64))
    """The node (its id in the config) whose settings add the pack's assets."""
    pack_id: Mapped[str] = mapped_column(String(64))
    """The library pack. No foreign key: a pack that goes (a partner's) leaves the subscription to say so."""
    version: Mapped[str] = mapped_column(String(64))
    """The pinned version: the one subscribed to, then whatever the live config's `pack.lock` has."""
    status: Mapped[str] = mapped_column(String(16), default="pending")
    proposals: Mapped[bool] = mapped_column(Boolean, default=True)
    """Whether a newer version comes in as an update proposal (a draft)."""
    draft_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_drafts.id"))
    """The draft that subscribes (pending) or unsubscribes (unsubscribing)."""
    proposal_draft_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_drafts.id"))
    """The open update proposal, if any: never more than one."""
    proposal_version: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("config_version_id", "kind", "name"),
        CheckConstraint(_in("kind", ASSET_KINDS), name="asset_kind"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    config_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_versions.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(80))


class Assignment(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        UniqueConstraint("config_version_id", "node_id", "setting_key"),
        CheckConstraint(_in("mode", MODES), name="assignment_mode"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    config_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_versions.id", ondelete="CASCADE"))
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    setting_key: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16))
    value: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Profile(Base):
    __tablename__ = "profiles"
    __table_args__ = (UniqueConstraint("user_id", "repo", "config_version_id", "harness"),)

    id: Mapped[uuid.UUID] = _uuid()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    repo: Mapped[str] = mapped_column(Text)
    """Normalised remote, or an empty string outside a git repo."""
    harness: Mapped[str] = mapped_column(String(32))
    config_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_versions.id", ondelete="CASCADE"))
    node_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id", ondelete="SET NULL"))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """The resolved, unsigned profile including the why trace."""
    created_at: Mapped[datetime] = _created()


class PolicyModule(Base):
    """A tenant's policy bundles compiled to one WebAssembly module (TEMPA-123), cached per set of sources:
    the CLI evaluates it locally. A build OPA rejected keeps its error instead of a module."""

    __tablename__ = "policy_modules"
    __table_args__ = (
        CheckConstraint(
            "(sha256 IS NOT NULL AND data IS NOT NULL AND error IS NULL) "
            "OR (sha256 IS NULL AND data IS NULL AND error IS NOT NULL)",
            name="policy_module_built_or_failed",
        ),
        Index("ix_policy_modules_sha256", "tenant_id", "sha256"),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    source_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    """Hex sha256 of the modules, the OPA version and the build format (`tempa_config.wasm.source_hash`)."""
    sha256: Mapped[str | None] = mapped_column(String(64))
    """Hex sha256 of the module's bytes: what the profile names and the download is verified against."""
    size: Mapped[int | None] = mapped_column(BigInteger)
    abi: Mapped[str | None] = mapped_column(String(16))
    opa: Mapped[str] = mapped_column(String(32))
    entrypoints: Mapped[list[str]] = mapped_column(JSONB, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    data: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    """The module, zlib-compressed; deferred so lookups never load it."""
    created_at: Mapped[datetime] = _created()


class KillListEntry(Base):
    __tablename__ = "kill_list"
    __table_args__ = (
        UniqueConstraint("tenant_id", "asset_kind", "asset_name"),
        CheckConstraint(_in("asset_kind", ASSET_KINDS), name="kill_asset_kind"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    asset_kind: Mapped[str] = mapped_column(String(16))
    asset_name: Mapped[str] = mapped_column(String(128))
    reason: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class AuditLog(Base):
    """Append-only (migration 0002): a trigger rejects UPDATE, DELETE and TRUNCATE. One hash chain per tenant
    (migration 0005)."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_tenant_at", "tenant_id", "at"),
        Index("ix_audit_log_tenant_chain", "tenant_id", "id"),
        Index("ix_audit_log_node_path", "node_path", postgresql_using="gist"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(Text)
    node_path: Mapped[str | None] = mapped_column(Ltree)
    """Node the event belongs to, for role scoping. Null for tenant-wide events."""
    channel: Mapped[str] = mapped_column(String(16), default="api")
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


AUDIT_FORWARD_KINDS = ("webhook", "otlp")


class AuditForwarding(Base):
    """Where a tenant's audit log is forwarded (TEMPA-133, docs/audit.md "Forwarding"): one destination per
    tenant, off until a platform owner sets it. The secret is in `tenant_secrets` (by name), never here.
    `cursor` is the id of the last audit row the destination acknowledged: delivery is at least once."""

    __tablename__ = "audit_forwarding"
    __table_args__ = (CheckConstraint(_in("kind", AUDIT_FORWARD_KINDS), name="audit_forwarding_kind"),)

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    url: Mapped[str] = mapped_column(Text)
    """An https URL with a public host and no credentials (checked when set, resolved at every delivery)."""
    secret_name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    cursor: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """Failed deliveries in a row; the backoff grows with it and a success resets it."""
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    """Why the last delivery failed (a status or a refused address), never a secret or a response body."""
    created_by: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class DeviceAuthorization(Base):
    """One run of the OAuth 2.0 device authorization grant (RFC 8628)."""

    __tablename__ = "device_authorizations"
    __table_args__ = (
        CheckConstraint(
            _in("status", ("pending", "approved", "denied", "consumed")), name="device_auth_status"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    """The tenant of the sign-in that approved it; unknown (null) until someone signs in (TEMPA-050)."""
    device_code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_code: Mapped[str] = mapped_column(String(16), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    device_name: Mapped[str | None] = mapped_column(Text)
    os: Mapped[str | None] = mapped_column(String(64))
    installation_id: Mapped[uuid.UUID | None] = mapped_column()
    """What the CLI sent with the code, handed on to the device."""
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    requested_tenant: Mapped[str | None] = mapped_column(String(64))
    """The tenant `tempa login --tenant` asked for (TEMPA-113): the sign-in may approve only that one."""
    login_provider: Mapped[str | None] = mapped_column(String(32))
    """The login that approved it (TEMPA-067), handed on to the device."""
    login_mfa: Mapped[bool | None] = mapped_column(Boolean)
    requested_ip: Mapped[str | None] = mapped_column(String(64))
    """The client address that asked for the code, for the confirmation page (TEMPA-211); cleared at the
    end."""
    confirm_hash: Mapped[str | None] = mapped_column(String(64))
    """The one-time token of the confirmation page, hashed (TEMPA-211): set once someone signed in for the
    code; the device is approved only by a POST carrying it, from the browser that entered the code."""
    oidc_state: Mapped[str | None] = mapped_column(String(64), unique=True)
    oidc_nonce: Mapped[str | None] = mapped_column(String(64))
    pkce_verifier: Mapped[str | None] = mapped_column(String(128))
    interval: Mapped[int] = mapped_column(Integer, default=5)
    entries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """How often the user code was entered on /device (TEMPA-235); past `MAX_CODE_ENTRIES` it is refused."""
    last_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class RefreshToken(Base):
    """Refresh tokens are stored hashed and rotate on every use; reuse of an old one revokes the chain. A
    rotation spends every unspent token of the device at one `used_at`; the tokens of the last rotation are
    still answered for a short grace window (`routes/device.py` `_refresh_grant`)."""

    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = _uuid()
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


INCIDENT_SEVERITIES = ("sev1", "sev2", "sev3", "sev4")
INCIDENT_STATUSES = ("investigating", "identified", "monitoring", "resolved")


class Incident(Base):
    """An incident the installation's operators post on the public status page (TEMPA-131). Global and
    system-only (migration 0032): it is about the installation, not a tenant. `updates` is the public
    timeline (`{at, status, message}`, oldest first); who posted it stays in the audit log."""

    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(_in("severity", INCIDENT_SEVERITIES), name="incident_severity"),
        CheckConstraint(_in("status", INCIDENT_STATUSES), name="incident_status"),
        Index("ix_incidents_started_at", "started_at"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    title: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    components: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    updates: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class InstallationIdentity(Base):
    """The installation's own random id (TEMPA-346, migration 0066): one row, made once, the id the opt-in
    status report carries. Global and system-only. It names no customer, tenant or host."""

    __tablename__ = "installation"
    __table_args__ = (CheckConstraint("singleton", name="installation_singleton"),)

    singleton: Mapped[bool] = mapped_column(
        Boolean, primary_key=True, default=True, server_default=text("true")
    )
    id: Mapped[uuid.UUID] = mapped_column(default=uuid.uuid4)
    created_at: Mapped[datetime] = _created()


class Signup(Base):
    """An organisation created through self-serve signup (TEMPA-105): which account created which tenant, for
    the per-account allowance and the daily cap. Global and system-only (migration 0036); deleted with its
    tenant or account."""

    __tablename__ = "signups"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_signups_tenant_id"),
        Index("ix_signups_account_id", "account_id"),
        Index("ix_signups_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    tenant_id: Mapped[str] = mapped_column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = _created()


FUNNEL_COUNTERS = ("visit_home", "visit_pricing", "visit_signup", "signup_started")


class FunnelDaily(Base):
    """How often one funnel step happened on one day (UTC), for the steps nothing else records (TEMPA-108):
    public page visits and signups started. A day, a step and a number: no address, user agent, tenant or
    person. Global and system-only (migration 0040)."""

    __tablename__ = "funnel_daily"
    __table_args__ = (CheckConstraint(_in("step", FUNNEL_COUNTERS), name="funnel_daily_step"),)

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    step: Mapped[str] = mapped_column(String(32), primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger, default=0)


class TelemetryDeletion(Base):
    """A deleted tenant's telemetry to delete from ClickHouse (TEMPA-055). Global and system-only (migration
    0011): it outlives its tenant, so it has no foreign key and no tenant can see it."""

    __tablename__ = "telemetry_deletions"
    __table_args__ = (Index("ix_telemetry_deletions_tenant_id", "tenant_id"),)

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(Text)
    """The operator who deleted the tenant."""
    requested_at: Mapped[datetime] = _created()
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When ClickHouse accepted the deletes; null while pending (no writer configured, or it failed)."""


SECRET_KINDS = (
    "git_token",
    "git_ssh_key",
    "webhook_secret",
    "mcp_credential",
    "audit_webhook_secret",
    "audit_otlp_credential",
    "pull_request_token",
)


class TenantSecret(Base):
    """A tenant's secret (TEMPA-053), envelope-encrypted (`tempa_api/secrets`): the value is encrypted with
    its own data key, and the data key is wrapped by the installation's key-encryption key (`kek_id`).

    The value columns are deferred: loading a row never reads them unless the code asks, and list queries
    select metadata columns only."""

    __tablename__ = "tenant_secrets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name"),
        CheckConstraint(_in("kind", SECRET_KINDS), name="tenant_secret_kind"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(128))
    """`git_token`, `git_ssh_key`, `webhook_secret`, `mcp_credential:<endpoint>` (or `<kind>:<label>`)."""
    kind: Mapped[str] = mapped_column(String(32))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    """Version byte, nonce and AES-256-GCM ciphertext of the value under the data key."""
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    """The data key, wrapped by the key-encryption key `kek_id`."""
    kek_id: Mapped[str] = mapped_column(String(64))
    public_key: Mapped[str | None] = mapped_column(Text)
    """For `git_ssh_key`: the OpenSSH public key (not secret; added as a deploy key)."""
    fingerprint: Mapped[str | None] = mapped_column(String(128))
    """For `git_ssh_key`: `SHA256:…` like `ssh-keygen -l`."""
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When the value was last replaced (null: never)."""
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    allowed_origin: Mapped[str | None] = mapped_column(Text)
    """For `mcp_credential`: the only origin (`https://host[:port]`) the credential is handed out for
    (TEMPA-220); null for other kinds and for credentials set before it."""


class McpClient(Base):
    """An MCP client that registered itself (TEMPA-092, dynamic client registration): a public client, no
    secret. Global and system-only (migration 0019): it registers before anyone signs in, and the same client
    connects people of any tenant. Unused a day after registering: removed at the next registration."""

    __tablename__ = "mcp_clients"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    """The client id handed out at registration (`tmc_…`)."""
    name: Mapped[str] = mapped_column(Text)
    """`client_name` as the client gave it (shown on the consent page as the client's own claim)."""
    redirect_uris: Mapped[list[Any]] = mapped_column(default=list)
    scope: Mapped[str] = mapped_column(Text)
    software_id: Mapped[str | None] = mapped_column(Text)
    software_version: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """The last authorization or token for it."""


class McpGrant(Base):
    """One person's consent to one MCP client in one tenant (TEMPA-092): the authorization code while it is
    pending, then the connection its tokens belong to. Revoking it stops its access and refresh tokens at
    once. A tenant table (`tenant_isolation`)."""

    __tablename__ = "mcp_grants"
    __table_args__ = (
        CheckConstraint(_in("status", ("pending", "active", "revoked")), name="mcp_grant_status"),
        Index("ix_mcp_grants_tenant_user", "tenant_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"))
    client_id: Mapped[str] = mapped_column(ForeignKey("mcp_clients.id"))
    provider: Mapped[str] = mapped_column(String(32))
    """How the person signed in for it: entra, google, github or email."""
    login_mfa: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    """The login provider proved multi-factor authentication at that sign-in (the login policy, TEMPA-067)."""
    scope: Mapped[str] = mapped_column(Text)
    resource: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    """SHA-256 of the authorization code; kept after redemption so a replayed code is recognised."""
    code_challenge: Mapped[str] = mapped_column(String(64))
    redirect_uri: Mapped[str] = mapped_column(Text)
    code_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    """The end of the connection: no token outlives it."""
    created_at: Mapped[datetime] = _created()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(Text)
    consented_tenants: Mapped[list[Any] | None] = mapped_column(JSONB)
    """The tenant ids the person allowed this connection to work in on the consent page, its own included
    (#579): `switch_tenant` moves it only among them. NULL for a grant from before: its own tenant only."""


class McpRefreshToken(Base):
    """A refresh token of an MCP grant, stored hashed; it rotates on every use, and a used one coming back
    revokes the grant (TEMPA-092). A tenant table (`tenant_isolation`)."""

    __tablename__ = "mcp_refresh_tokens"

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    grant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mcp_grants.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


# --- per-user sign-in to MCP servers (TEMPA-283): tempa-api is the OAuth client ---------------------------


class McpOAuthClient(Base):
    """tempa-api registered as an OAuth client at an MCP server's authorization server, once per tenant,
    authorization server and redirect URI (dynamic client registration, RFC 7591). A confidential client's
    secret is envelope-encrypted like a tenant secret (`secret_*`, deferred). A tenant table."""

    __tablename__ = "mcp_oauth_clients"
    __table_args__ = (UniqueConstraint("tenant_id", "issuer", "redirect_uri"),)

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    issuer: Mapped[str] = mapped_column(Text)
    redirect_uri: Mapped[str] = mapped_column(Text)
    client_id: Mapped[str] = mapped_column(Text)
    auth_method: Mapped[str] = mapped_column(String(32))
    """How it authenticates at the token endpoint: `none`, `client_secret_basic` or `client_secret_post`."""
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    secret_wrapped_key: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    kek_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


MCP_CONNECTION_STATUSES = ("connected", "needs_reconnect")


class McpUserConnection(Base):
    """A person's own sign-in to a `per-user` MCP endpoint (TEMPA-283): their refresh token and the current
    access token, each envelope-encrypted with the tenant, the user and the endpoint as AAD (deferred
    columns; never in a response, a log or the audit). Bound to the origin the server's metadata named, so a
    token never goes to another host. A tenant table; gone with the user."""

    __tablename__ = "mcp_user_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "endpoint"),
        CheckConstraint(_in("status", MCP_CONNECTION_STATUSES), name="mcp_user_connection_status"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="connected")
    resource: Mapped[str] = mapped_column(Text)
    """The protected resource (RFC 9728) the tokens are for: the endpoint's url when connected."""
    origin: Mapped[str] = mapped_column(Text)
    """`https://host[:port]` of the resource: the only place the access token is sent."""
    issuer: Mapped[str] = mapped_column(Text)
    client_ref: Mapped[uuid.UUID] = mapped_column(ForeignKey("mcp_oauth_clients.id", ondelete="CASCADE"))
    token_endpoint: Mapped[str] = mapped_column(Text)
    revocation_endpoint: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[str | None] = mapped_column(Text)
    refresh_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    refresh_wrapped_key: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    access_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    access_wrapped_key: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    kek_id: Mapped[str] = mapped_column(String(64))
    access_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connected_at: Mapped[datetime] = _created()
    refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When a refresh was refused (the connection then needs a reconnect)."""


MCP_CONNECT_FLOWS = ("web", "device")


class McpConnectState(Base):
    """A connect flow in progress (TEMPA-283): the authorization request's state (hashed), the PKCE verifier,
    the person and the browser it is bound to (the hash of a cookie only that browser holds). Single use,
    minutes long. A tenant table; the callback finds it by its state in the system context."""

    __tablename__ = "mcp_connect_states"
    __table_args__ = (CheckConstraint(_in("flow", MCP_CONNECT_FLOWS), name="mcp_connect_state_flow"),)

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(String(64))
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    binding_hash: Mapped[str] = mapped_column(String(64))
    code_verifier: Mapped[str] = mapped_column(Text)
    client_ref: Mapped[uuid.UUID] = mapped_column(ForeignKey("mcp_oauth_clients.id", ondelete="CASCADE"))
    resource: Mapped[str] = mapped_column(Text)
    issuer: Mapped[str] = mapped_column(Text)
    token_endpoint: Mapped[str] = mapped_column(Text)
    revocation_endpoint: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[str | None] = mapped_column(Text)
    flow: Mapped[str] = mapped_column(String(16))
    """Where the person started: `web` (Me, Connections) or `device` (the `tempa login` confirmation page)."""
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


LIBRARY_VISIBILITIES = ("public", "partner_clients", "private")
"""Who sees a library pack (TEMPA-117): every tenant, the publishing partner's clients, or the publisher."""


class LibraryPack(Base):
    """A library pack (TEMPA-117): global, published by the installation (`publisher` null) or, later, by a
    partner tenant for its clients (TEMPA-169). Its own row-level security policies (migration 0023): every
    tenant reads public packs, a partner's clients its `partner_clients` packs, a publisher its own; only the
    system context writes installation packs."""

    __tablename__ = "library_packs"
    __table_args__ = (
        CheckConstraint(_in("visibility", LIBRARY_VISIBILITIES), name="library_pack_visibility"),
        CheckConstraint(
            "publisher IS NOT NULL OR visibility <> 'partner_clients'", name="library_pack_partner_clients"
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    """The pack's slug (`pack.yaml` id), unique on the installation."""
    publisher: Mapped[str | None] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    """Null: the installation ("tempa"). A tenant id: that tenant publishes it (a partner, TEMPA-169)."""
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    visibility: Mapped[str] = mapped_column(String(16), default="public")
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()
    """The newest publish (or visibility change)."""


class LibraryBlob(Base):
    """One file's content in a library pack, by its sha256 (like `ConfigBlob`, TEMPA-078), stored once per
    pack however many versions have it. Kept per pack so whoever may read the pack may read its blobs, and
    nothing else. Immutable (migration 0023)."""

    __tablename__ = "library_blobs"
    __table_args__ = (CheckConstraint(_in("compression", ("zlib",)), name="library_blob_compression"),)

    pack_id: Mapped[str] = mapped_column(ForeignKey("library_packs.id", ondelete="CASCADE"), primary_key=True)
    hash: Mapped[str] = mapped_column(String(71), primary_key=True)
    size: Mapped[int] = mapped_column(BigInteger)
    compression: Mapped[str] = mapped_column(String(8), default="zlib")
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = _created()


class LibraryPackVersion(Base):
    """One published version of a library pack: its files (a manifest content-addressed like a config bundle,
    TEMPA-078), the loaded `pack.yaml` and its changelog. Immutable once published; yanking (a reason, who,
    when) marks it not installable and is the only change a version allows (a trigger, migration 0023)."""

    __tablename__ = "library_pack_versions"

    pack_id: Mapped[str] = mapped_column(ForeignKey("library_packs.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[str] = mapped_column(String(64), primary_key=True)
    """Semantic version (`pack.yaml` version)."""
    bundle_id: Mapped[str] = mapped_column(String(71))
    """`sha256:<hex>` of the canonical manifest, as for a config bundle."""
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """`{path: {"blob": "sha256:…", "mode": "100644" | "100755"}}`."""
    file_count: Mapped[int] = mapped_column(Integer)
    total_size: Mapped[int] = mapped_column(BigInteger)
    pack: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """`pack.yaml` as loaded and validated (`tempa_config.pack.PackFile`)."""
    changelog: Mapped[list[Any]] = mapped_column(JSONB)
    requires_tempa: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[datetime] = _created()
    published_by: Mapped[str] = mapped_column(Text)
    yanked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    yanked_by: Mapped[str | None] = mapped_column(Text)
    yank_reason: Mapped[str | None] = mapped_column(Text)


NOTIFICATION_DELIVERY_STATUSES = ("pending", "sent", "failed")


class NotificationEvent(Base):
    """The notifications' outbox (TEMPA-279, migration 0060): a change adds a row in its own transaction, the
    notification job turns it into mails for the people who can act on it. Unique per (tenant, kind, subject,
    period): the same event is never queued twice."""

    __tablename__ = "notification_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "kind", "subject", "period", name="uq_notification_events_key"),
        Index(
            "ix_notification_events_due",
            "tenant_id",
            "not_before",
            postgresql_where=text("processed_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(Text)
    """What the event is about: a draft id, a join request id."""
    period: Mapped[str] = mapped_column(String(64))
    """Which occurrence: `open` for a draft awaiting approval, `approved:<id>`, `published`."""
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    """Counts, ids and titles the mail needs; never a secret or a token."""
    not_before: Mapped[datetime] = _created()
    """Not handled before then: a draft's quiet period, so a burst of edits makes one mail."""
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class NotificationDelivery(Base):
    """One mail for one person (TEMPA-279). Unique per (tenant, kind, subject, period, person): a retried job,
    a second replica or a redelivered event never sends it twice. Kept until the retention removes it."""

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "kind", "subject", "period", "user_id", name="uq_notification_deliveries_key"
        ),
        CheckConstraint(_in("status", NOTIFICATION_DELIVERY_STATUSES), name="notification_delivery_status"),
        Index("ix_notification_deliveries_pending", "tenant_id", postgresql_where=text("status = 'pending'")),
        Index("ix_notification_deliveries_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(Text)
    period: Mapped[str] = mapped_column(String(64))
    """The occurrence, as on the event; the ISO week of a digest, the day of an alert."""
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    mail_subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    """Plain text with links to tempa-web; no secret, no token, and in digests and alerts no person."""
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    """Why the last try failed, as the mail transport says it (never a credential)."""
    created_at: Mapped[datetime] = _created()
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationSetting(Base):
    """A person's notification choices in one tenant (TEMPA-279): on or off per kind (absent: the default of
    their roles) and the digest day."""

    __tablename__ = "notification_settings"
    __table_args__ = (
        CheckConstraint(
            "digest_day IS NULL OR digest_day BETWEEN 0 AND 6", name="notification_settings_digest_day"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    kinds: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    """`{kind: true | false}`; a kind that is absent follows the person's roles."""
    digest_day: Mapped[int | None] = mapped_column(SmallInteger)
    """0 Monday to 6 Sunday (Europe/Amsterdam); None: Monday."""
    updated_at: Mapped[datetime] = _created()


BRANDING_IMAGE_TYPES = ("image/png", "image/webp")
"""The image types a branding logo or favicon may have (#676): no SVG, Tempa has no SVG sanitiser."""
_HEX = "'^#[0-9a-f]{6}$'"


class TenantBranding(Base):
    """A partner's client's branding (#676): its display name, colours (lower-case `#rrggbb`), logos for a
    light and a dark ground and a favicon. Set by the managing partner only; the tenant reads it. The image
    columns are deferred: list and detail answers say `has_logo_light` and friends, the bytes go out only
    through the asset endpoint."""

    __tablename__ = "tenant_branding"
    __table_args__ = (
        CheckConstraint("char_length(display_name) BETWEEN 1 AND 80", name="tenant_branding_display_name"),
        CheckConstraint(f"accent ~ {_HEX}", name="tenant_branding_accent"),
        CheckConstraint(f"accent_2 IS NULL OR accent_2 ~ {_HEX}", name="tenant_branding_accent_2"),
        *(
            CheckConstraint(
                f"({name} IS NULL) = ({name}_type IS NULL) AND "
                f"({name}_type IS NULL OR {_in(f'{name}_type', BRANDING_IMAGE_TYPES)})",
                name=f"tenant_branding_{name}",
            )
            for name in ("logo_light", "logo_dark", "favicon")
        ),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    accent: Mapped[str] = mapped_column(String(7))
    accent_2: Mapped[str | None] = mapped_column(String(7))
    logo_light: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    """For a light ground (the light mode, print, documents)."""
    logo_light_type: Mapped[str | None] = mapped_column(String(16))
    logo_dark: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    """For a dark ground (the console's default, the sign-in page)."""
    logo_dark_type: Mapped[str | None] = mapped_column(String(16))
    favicon: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    favicon_type: Mapped[str | None] = mapped_column(String(16))
    updated_at: Mapped[datetime] = _created()
    updated_by: Mapped[str] = mapped_column(Text)


DECISION_TRAIL_TRIGGERS = ("pull_request", "push")
"""What captured a segment of a decision trail (#678): the pull request's creation, or a push to it."""


class DecisionTrail(Base):
    """The agent's complete history for one pull request (#678, migration 0064): one per (tenant, repo, pull
    request), its transcript in `DecisionTrailSegment`s. `updated_at` is the last segment's time, from which
    the retention purge counts."""

    __tablename__ = "decision_trails"
    __table_args__ = (
        UniqueConstraint("tenant_id", "repo", "pr_number", name="uq_decision_trails_pull_request"),
        CheckConstraint("pr_number > 0", name="ck_decision_trails_pr_number"),
        Index("ix_decision_trails_work_item", "tenant_id", "work_item"),
        Index("ix_decision_trails_updated", "tenant_id", "updated_at"),
        Index("ix_decision_trails_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    repo: Mapped[str] = mapped_column(Text)
    """The repo as the profile names it (`normalize_remote`), for example github.com/devleaps/tempa."""
    pr_number: Mapped[int] = mapped_column(Integer)
    pr_url: Mapped[str] = mapped_column(Text)
    branch: Mapped[str | None] = mapped_column(Text)
    work_item: Mapped[str | None] = mapped_column(Text)
    """The work item key the session worked on (`org/repo#45`), as the work board knows it."""
    node: Mapped[str | None] = mapped_column(Text)
    """The node whose profile turned the decision trail on (its id)."""
    harness: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    """Who captured the first segment."""
    segments: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    """The transcript's size, uncompressed, over every segment."""
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class DecisionTrailSegment(Base):
    """One capture of a decision trail (#678): the redacted transcript lines since the previous segment, gzip
    compressed, chained to the previous segment by hash. Never updated (a trigger refuses it)."""

    __tablename__ = "decision_trail_segments"
    __table_args__ = (
        UniqueConstraint("trail_id", "seq", name="uq_decision_trail_segments_seq"),
        UniqueConstraint("trail_id", "content_sha256", name="uq_decision_trail_segments_content"),
        CheckConstraint(_in("trigger", DECISION_TRAIL_TRIGGERS), name="ck_decision_trail_segments_trigger"),
        Index("ix_decision_trail_segments_session", "tenant_id", "session_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    trail_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("decision_trails.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    """1 for the first segment, then 2, 3, ... in the order they were stored."""
    trigger: Mapped[str] = mapped_column(String(16))
    session_id: Mapped[str] = mapped_column(Text)
    harness: Mapped[str] = mapped_column(String(32))
    profile_version: Mapped[str | None] = mapped_column(Text)
    head_sha: Mapped[str | None] = mapped_column(String(64))
    entries: Mapped[int] = mapped_column(Integer)
    """Transcript lines (JSONL records) in the segment."""
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    """The segment's redacted transcript, uncompressed."""
    redactions: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """Secrets replaced by a marker, by the CLI and again by tempa-api."""
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    """The redacted JSONL, gzip-compressed. Never in a list or detail answer."""
    content_sha256: Mapped[str] = mapped_column(String(64))
    """sha256 of the redacted JSONL, uncompressed."""
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(Text)
    """The actor that uploaded it, as the audit log names them."""
    created_at: Mapped[datetime] = _created()


DECISION_TRAIL_PART_KINDS = ("content", "gap", "end")
"""What a part of a session's decision trail is: transcript lines, something that is not there, or its end."""


class DecisionTrailSession(Base):
    """One agent session's decision trail (migration 0068): one per (tenant, person, session id), its
    transcript in `DecisionTrailSessionPart`s. Whether it is complete is derived from the counters
    (`services.session_trail.completeness`), never stored. `updated_at` is the last part's arrival, from which
    the retention purge counts."""

    __tablename__ = "decision_trail_sessions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "session_id", name="uq_decision_trail_sessions_session"),
        Index("ix_decision_trail_sessions_updated", "tenant_id", "updated_at"),
        Index("ix_decision_trail_sessions_work_item", "tenant_id", "work_item"),
        Index("ix_decision_trail_sessions_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    """Whose session it is: only a device of this person adds to it."""
    session_id: Mapped[str] = mapped_column(Text)
    """The harness's own id of the session."""
    harness: Mapped[str] = mapped_column(String(32))
    repo: Mapped[str | None] = mapped_column(Text)
    """The repo of the first part (`normalize_remote`); null outside a repo with a remote."""
    branch: Mapped[str | None] = mapped_column(Text)
    work_item: Mapped[str | None] = mapped_column(Text)
    node: Mapped[str | None] = mapped_column(Text)
    last_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """The highest part number received; with `parts` it tells whether any before it are missing."""
    parts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    gaps: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """Parts that say something is not there."""
    end_seq: Mapped[int | None] = mapped_column(Integer)
    """The number of the last `end` part; the session went on when `last_seq` is higher."""
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When the session was known to belong to a pull request; null: the shorter retention applies."""
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class DecisionTrailSessionPart(Base):
    """One part of a session's decision trail (migration 0068), as the CLI numbered it (`seq`). `position` is
    the order of arrival, which the hash chain follows. Never updated (a trigger refuses it)."""

    __tablename__ = "decision_trail_session_parts"
    __table_args__ = (
        UniqueConstraint("trail_id", "seq", name="uq_decision_trail_session_parts_seq"),
        UniqueConstraint("trail_id", "position", name="uq_decision_trail_session_parts_position"),
        CheckConstraint(_in("kind", DECISION_TRAIL_PART_KINDS), name="ck_decision_trail_session_parts_kind"),
        CheckConstraint("seq > 0", name="ck_decision_trail_session_parts_seq"),
        CheckConstraint(
            "(kind = 'content') = (content IS NOT NULL)", name="ck_decision_trail_session_parts_content"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    trail_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("decision_trail_sessions.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32))
    """A gap's reason (`queue_size`, `turned_off`, ...) or how the session ended."""
    agent_id: Mapped[str | None] = mapped_column(Text)
    """The subagent whose own transcript this is; null for the session's."""
    agent_type: Mapped[str | None] = mapped_column(Text)
    harness: Mapped[str] = mapped_column(String(32))
    repo: Mapped[str | None] = mapped_column(Text)
    branch: Mapped[str | None] = mapped_column(Text)
    head_sha: Mapped[str | None] = mapped_column(String(64))
    profile_version: Mapped[str | None] = mapped_column(Text)
    entries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """Transcript lines in the part, or lost in a gap (0: not known)."""
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    """The part's redacted transcript, uncompressed."""
    redactions: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lost_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    """How much transcript a gap stands for, as far as the CLI knows."""
    content: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    """The redacted JSONL, gzip-compressed; null for a gap or an end."""
    content_sha256: Mapped[str] = mapped_column(String(64))
    """sha256 of the redacted JSONL, uncompressed (of nothing, for a gap or an end)."""
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When the CLI read it, by the developer's clock; `created_at` is when it arrived."""
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


DECISION_TRAIL_LINK_WAYS = ("tool_call", "content", "same_change")
"""How a session was linked to a commit: a tool call of the session made it, it holds a file exactly as the
session left it, or it is the same change as a commit that is linked (rebased, cherry-picked)."""
DECISION_TRAIL_MERGE_WAYS = ("merge", "squash", "rebase")


class DecisionTrailCommit(Base):
    """A session's link to a commit (migration 0069), reported by the developer's machine. Chained per session
    in the order of arrival (`position`). Never updated (a trigger refuses it)."""

    __tablename__ = "decision_trail_commits"
    __table_args__ = (
        UniqueConstraint("trail_id", "repo", "sha", "how", name="uq_decision_trail_commits_link"),
        UniqueConstraint("trail_id", "position", name="uq_decision_trail_commits_position"),
        CheckConstraint(_in("how", DECISION_TRAIL_LINK_WAYS), name="ck_decision_trail_commits_how"),
        Index(
            "ix_decision_trail_commits_sha",
            "tenant_id",
            "sha",
            postgresql_ops={"sha": "varchar_pattern_ops"},
        ),
        Index("ix_decision_trail_commits_patch", "tenant_id", "patch_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    trail_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("decision_trail_sessions.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    repo: Mapped[str] = mapped_column(Text)
    """The commit's repo (`normalize_remote`), which can be another one than the session started in."""
    sha: Mapped[str] = mapped_column(String(64))
    branch: Mapped[str | None] = mapped_column(Text)
    how: Mapped[str] = mapped_column(String(16))
    source_sha: Mapped[str | None] = mapped_column(String(64))
    """`same_change`: the linked commit that has the same change."""
    patch_id: Mapped[str | None] = mapped_column(String(64))
    """`git patch-id` of the commit's change; null for a merge or an empty commit."""
    part_seq: Mapped[int | None] = mapped_column(Integer)
    """The session's last part when the link was made: the parts up to it cover the commit."""
    files_matched: Mapped[int | None] = mapped_column(Integer)
    """`content`: how many of the commit's files are exactly as the session left them."""
    files_changed: Mapped[int | None] = mapped_column(Integer)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class DecisionTrailPullCommits(Base):
    """What is known of a pull request's commits (migration 0069): the commits on its branch at one moment
    (`commits`; the last such row counts), or the commits it was merged as (`merged`). Chained per pull
    request. Never updated (a trigger refuses it)."""

    __tablename__ = "decision_trail_pull_commits"
    __table_args__ = (
        UniqueConstraint("trail_id", "position", name="uq_decision_trail_pull_commits_position"),
        CheckConstraint(
            _in("kind", ("commits", "merged")),
            name="ck_decision_trail_pull_commits_kind",
        ),
        CheckConstraint(
            "(kind = 'merged') = (how IS NOT NULL)", name="ck_decision_trail_pull_commits_merged"
        ),
        CheckConstraint(_in("how", DECISION_TRAIL_MERGE_WAYS), name="ck_decision_trail_pull_commits_how"),
        Index(
            "ix_decision_trail_pull_commits_commits",
            "commits",
            postgresql_using="gin",
            postgresql_ops={"commits": "jsonb_path_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    trail_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("decision_trails.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    head_sha: Mapped[str] = mapped_column(String(64))
    """The pull request's last commit."""
    base: Mapped[str | None] = mapped_column(Text)
    """The branch the commits were counted from."""
    how: Mapped[str | None] = mapped_column(String(16))
    truncated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    """There are more commits than one report carries."""
    commits: Mapped[list[Any]] = mapped_column(JSONB)
    """`{sha, patch_id, merge, committed_at}`, oldest first; of a `merged` row `{sha, source_sha}`."""
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class GitConnection(Base):
    """An organisation on a Git host whose pull requests get the decision trail check (migration 0070,
    `services.trail_check_sync`). Its token is the tenant secret `pull_request_token:<organization>`."""

    __tablename__ = "git_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "kind", "organization", name="uq_git_connections_organization"),
        CheckConstraint(_in("kind", ("azure_devops",)), name="ck_git_connections_kind"),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(32))
    organization: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """Looks that failed in a row; the next one waits longer."""
    last_error: Mapped[str | None] = mapped_column(Text)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    running_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """A replica works on it, until this moment at the latest."""
    updated_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class TrailCheckRepo(Base):
    """A repo of a connection where the check applies, as last seen (migration 0070)."""

    __tablename__ = "trail_check_repos"
    __table_args__ = (UniqueConstraint("connection_id", "host_id", name="uq_trail_check_repos_host_id"),)

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    connection_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("git_connections.id", ondelete="CASCADE"))
    host_id: Mapped[str] = mapped_column(Text)
    """The host's id of the repo."""
    repo: Mapped[str] = mapped_column(Text)
    default_branch: Mapped[str | None] = mapped_column(Text)
    node: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(String(8))
    set_by: Mapped[str | None] = mapped_column(Text)
    """The node whose `decision_trail_check` applies."""
    required: Mapped[bool | None] = mapped_column(Boolean)
    """Whether the host requires the status on the default branch; null: not known."""
    required_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen_at: Mapped[datetime] = _created()


TRAIL_CHECK_STATUSES = ("open", "merged", "abandoned", "off")
TRAIL_CHECK_STATES = ("pending", "passed", "failed", "off")
TRAIL_CHECK_VALUES = ("block", "warn", "off")


class TrailCheckPull(Base):
    """A pull request the check knows (migration 0070), with its commits as the host lists them."""

    __tablename__ = "trail_check_pulls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "repo", "number", name="uq_trail_check_pulls_number"),
        CheckConstraint(_in("status", TRAIL_CHECK_STATUSES), name="ck_trail_check_pulls_status"),
        Index("ix_trail_check_pulls_open", "connection_id", postgresql_where=text("status = 'open'")),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("git_connections.id", ondelete="SET NULL")
    )
    host_repo: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """The repo on the host (`git_hosts.HostRepo`), also once the check no longer applies there."""
    repo: Mapped[str] = mapped_column(Text)
    number: Mapped[int] = mapped_column(Integer)
    url: Mapped[str] = mapped_column(Text)
    base: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))
    """`off`: still open, but the check no longer applies."""
    node: Mapped[str] = mapped_column(Text)
    head_sha: Mapped[str | None] = mapped_column(String(64))
    iteration: Mapped[int | None] = mapped_column(Integer)
    commits: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    truncated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    head_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When the last commit was first seen: reports of the developer's machine may still come then."""
    refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    posted: Mapped[str | None] = mapped_column(Text)
    """The status the host shows now."""
    bypassed: Mapped[bool | None] = mapped_column(Boolean)
    """Completed by somebody who bypassed the branch policies."""
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime] = _created()
    created_at: Mapped[datetime] = _created()


class TrailCheckResult(Base):
    """What the check said about a pull request, a row per change (migration 0070). Never updated (a trigger
    refuses it)."""

    __tablename__ = "trail_check_results"
    __table_args__ = (
        CheckConstraint(_in("state", TRAIL_CHECK_STATES), name="ck_trail_check_results_state"),
        CheckConstraint(_in("value", TRAIL_CHECK_VALUES), name="ck_trail_check_results_value"),
        Index("ix_trail_check_results_pull", "pull_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    pull_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trail_check_pulls.id", ondelete="CASCADE"))
    head_sha: Mapped[str] = mapped_column(String(64))
    iteration: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(String(8))
    """The setting that applied, and below the node that set it."""
    set_by: Mapped[str | None] = mapped_column(Text)
    commits: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """Per commit what was known of it (`services.trail_check.Outcome`)."""
    created_at: Mapped[datetime] = _created()


class TrailDeclaration(Base):
    """A person's statement about named commits: made without an agent, or why their trail is missing
    (migration 0070). Never updated (a trigger refuses it)."""

    __tablename__ = "trail_declarations"
    __table_args__ = (
        CheckConstraint(_in("kind", ("no_agent", "trail_missing")), name="ck_trail_declarations_kind"),
        Index(
            "ix_trail_declarations_commits",
            "commits",
            postgresql_using="gin",
            postgresql_ops={"commits": "jsonb_path_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid()
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"))
    repo: Mapped[str] = mapped_column(Text)
    number: Mapped[int] = mapped_column(Integer)
    """The pull request it was made in."""
    kind: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    commits: Mapped[list[Any]] = mapped_column(JSONB)
    user_id: Mapped[uuid.UUID | None]
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
