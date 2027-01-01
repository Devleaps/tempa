"""Tamper-evident audit log: every row stores the hash of the previous row of the same tenant.

Rows are only ever inserted (the database rejects UPDATE, DELETE and TRUNCATE). Each tenant has its own chain
(TEMPA-051: row-level security shows a tenant only its own rows, so its chain must not depend on anyone
else's). `verify` recomputes every chain it can see; any edited, removed or re-ordered row breaks its
tenant's chain from that point on.
"""

import hashlib
import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Path
from tempa_api.db.models import AuditLog
from tempa_api.services.tree import ltree_path

GENESIS = "0" * 64
# Which front door a request came in through; set per request by the channel middleware in main.py.
current_channel: ContextVar[str] = ContextVar("tempa_channel", default="api")
# With the tenant's hash, serialises a tenant's writers so its chain never forks; any constant works.
_CHAIN_LOCK = 7_402_617


class Action(StrEnum):
    CONFIG_PUBLISH = "config.publish"
    CONFIG_REJECTED = "config.rejected"
    CONFIG_ROLLBACK = "config.rollback"
    CONFIG_GC = "config.gc"
    """Garbage collection of the tenant's config store (TEMPA-078): bundles and blobs no version uses."""
    CONFIG_SOURCE_CHANGE = "config.source_change"
    """The tenant's config source or its pinned SSH host keys changed (TEMPA-079): set, cleared, or pinned on
    the first connection. Details name the kind, host, branch, folder and secret name, never a value."""
    CONFIG_SYNC = "config.sync"
    """A platform owner asked for a sync of the tenant's config source now (TEMPA-079)."""
    CONFIG_DRAFT_CREATE = "config.draft_create"
    """A config draft was started (TEMPA-084); its edits are `config.draft_edit`, its publish
    `config.publish`."""
    CONFIG_DRAFT_EDIT = "config.draft_edit"
    """A config draft changed (TEMPA-098): a file put, deleted or renamed, a rebase, or structured tree,
    asset or policy operations; details name the operation, the paths (at most 20) and the new revision,
    never content."""
    CONFIG_DRAFT_DISCARD = "config.draft_discard"
    CONFIG_EXPORT = "config.export"
    """The live config was pushed as a commit on a new branch of the tenant's config repo (TEMPA-090): details
    name the repo, branch, commit, its base and the files changed."""
    CONFIG_IMPORT = "config.import"
    """The config repo's head was imported as the managed config (TEMPA-090): the version and the mode."""
    CONFIG_PULL_REQUEST = "config.pull_request"
    """A Git tenant's draft was pushed as a branch of its config repo, with a pull request opened through the
    GitHub App or its page to open one (TEMPA-089): the branch, commit, revision and URL."""
    CONFIG_MODE_CHANGE = "config.mode_change"
    """The tenant's source of truth was switched (`config_mode` git or managed, TEMPA-090)."""
    CONFIG_STAGE = "config.stage"
    """A validated version was staged on canary nodes (TEMPA-091): details name the version, the nodes and the
    draft. Its promotion to everyone is `config.publish` with `details.rollout`."""
    CONFIG_ROLLOUT_ABORT = "config.rollout_abort"
    """A staged rollout ended without a promotion: a person aborted it, or another version went live."""
    KILL_SWITCH_ENGAGE = "kill_switch.engage"
    """A kill switch was engaged on the tenant or a node (TEMPA-091): its mode, fallback and reason."""
    KILL_SWITCH_RELEASE = "kill_switch.release"
    CONFIG_APPROVE = "config.approve"
    """Someone approved a revision of a config draft (TEMPA-088): details name the revision, the level the
    draft changes and how many approvals it now has; the publish lists every approval."""
    CONFIG_APPROVAL_WITHDRAW = "config.approval_withdraw"
    CONFIG_UPLOAD = "config.upload"
    """A config package was uploaded (TEMPA-082) and became a draft: details name the archive (file name,
    sha256, size, format) and the draft's base. Its publish is `config.publish` with source `upload`."""
    LOGIN = "auth.login"
    DEVICE_LOGIN = "device.login"
    DEVICE_REVOKE = "device.revoke"
    DEVICE_REVOKE_OWN = "device.revoke_own"
    """A person revoked one of their own devices (TEMPA-277): My devices in tempa-web, or the MCP tool."""
    DEVICE_REPLACE = "device.replace"
    """A new login on the same installation, by the same user, ended the previous one; details name the new
    login (`replaced_by`)."""
    EXCEPTION_REQUEST = "exception.request"
    """A developer asked for an exception from one of their denied tool calls (TEMPA-278): details name the
    request's tool, policy ids and node, never the reason or command."""
    EXCEPTION_DRAFT = "exception.draft"
    """An approver turned an exception request into a config draft with a policy exception (TEMPA-278)."""
    EXCEPTION_DECLINE = "exception.decline"
    EXCEPTION_WITHDRAW = "exception.withdraw"
    NOTIFICATION_SETTINGS = "notification.settings_change"
    """A person changed their own notification settings (TEMPA-279): which kinds of mail and the digest day;
    details name what changed."""
    ROLE_CHANGE = "role.change"
    KILL_LIST_ADD = "kill_list.add"
    KILL_LIST_REMOVE = "kill_list.remove"
    ACCOUNT_LINK = "account.link"
    """Before TEMPA-212: a new login joined an existing account by its verified e-mail. No longer written."""
    ACCOUNT_LOGIN_ADDED = "account.login_added"
    """A signed-in person added a login to their account (TEMPA-212, Add a login)."""
    ACCOUNT_LOGIN_REMOVED = "account.login_removed"
    TENANT_SETTINGS_CHANGE = "tenant.settings_change"
    TENANT_ONBOARDING_CHANGE = "tenant.onboarding_change"
    MEMBER_GRANT = "member.grant"
    MEMBER_REVOKE = "member.revoke"
    MEMBER_INVITE = "member.invite"
    MEMBER_INVITE_ACCEPT = "member.invite_accept"
    MEMBER_INVITE_REVOKE = "member.invite_revoke"
    # Verified domains and joining by e-mail domain (TEMPA-065).
    DOMAIN_ADD = "domain.add"
    DOMAIN_VERIFY = "domain.verify"
    DOMAIN_LAPSE = "domain.lapse"
    """A check (verify now, or the periodic recheck) no longer found the TXT record: joining stops."""
    DOMAIN_POLICY_CHANGE = "domain.policy_change"
    DOMAIN_REMOVE = "domain.remove"
    MEMBER_DOMAIN_JOIN = "member.domain_join"
    MEMBER_JOIN_REQUEST = "member.join_request"
    MEMBER_JOIN_APPROVE = "member.join_approve"
    MEMBER_JOIN_DENY = "member.join_deny"
    # The tenant's encrypted secrets (TEMPA-053): details name the secret, never its value.
    SECRET_SET = "secret.set"
    SECRET_DELETE = "secret.delete"
    SECRET_GENERATE = "secret.generate"
    CONFIG_TOKEN_CREATE = "config_token.create"
    """A platform owner made a config token for CI (TEMPA-083); the token itself is never in the log."""
    CONFIG_TOKEN_REVOKE = "config_token.revoke"
    GITHUB_APP_INSTALL = "github_app.install"
    """A platform owner started installing the GitHub App (the signed state was handed out)."""
    GITHUB_APP_BIND = "github_app.bind"
    """A platform owner bound an installation of the GitHub App to the tenant (TEMPA-080)."""
    GITHUB_APP_UNBIND = "github_app.unbind"
    # Tenant lifecycle (TEMPA-055): recorded in the target tenant and in the operator's home tenant.
    TENANT_CREATE = "tenant.create"
    TENANT_SUSPEND = "tenant.suspend"
    TENANT_REACTIVATE = "tenant.reactivate"
    TENANT_EXPORT = "tenant.export"
    TENANT_DELETE = "tenant.delete"
    """Home tenant only: the deleted tenant's own log is deleted later, by the purge job."""
    TENANT_AUDIT_PURGE = "tenant.audit_purge"
    """Home tenant only: the purge job erased a deleted tenant's audit log and tenant row (TEMPA-227)."""
    TENANT_RESTORE = "tenant.restore"
    """A tenant was restored from its export (TEMPA-130); in the tenant and the operator's home tenant."""
    TENANT_IMPORT = "tenant.import"
    """A tenant was imported from another installation's export (TEMPA-337): the last entry after its own
    audit log, which arrives as it was; also in the operator's home tenant when that is another."""
    TENANT_EXPORT_SECRETS = "tenant.export_secrets"
    """The tenant's secrets left in a passphrase-sealed file for a move (TEMPA-337): names only, never a
    value."""
    TELEMETRY_DELETE = "telemetry.delete"
    """Home tenant only: ClickHouse accepted the deletes of a deleted tenant's telemetry."""
    TELEMETRY_RETENTION_PURGE = "telemetry.retention_purge"
    """The retention purge deleted the tenant's telemetry older than its retention (TEMPA-285)."""
    # The operator console (TEMPA-057): recorded in the target tenant and in the operator's home tenant.
    TENANT_OPERATOR_SETTINGS = "tenant.operator_settings_change"
    """The operator changed a tenant's operator-only platform keys (Entra directories, rate limits)."""
    TENANT_SUPPORT_VIEW = "tenant.support_view"
    """An operator read a tenant's support view (tree, effective profile, fleet summary, audit entries)."""
    OPERATOR_SEARCH = "operator.search"
    """Home tenant only: an operator searched tenants, people and devices (TEMPA-282); details the query and
    the counts found per kind, `target` null."""
    USAGE_METER = "usage.meter"
    """Home tenant only: an operator metered a range of days again (TEMPA-072); details name the range, the
    tenants and the failures, never a person."""
    EVIDENCE_REPORT = "evidence.report"
    """A platform owner generated the evidence report on AI use and governance for a period (TEMPA-134)."""
    EVIDENCE_DPIA_STARTER = "evidence.dpia_starter"
    """A platform owner or an auditor of the whole tenant downloaded the DPIA starter (TEMPA-293)."""
    # The decision trail (#678): the agent's history per pull request. Details never hold transcript text.
    DECISION_TRAIL_CAPTURE = "decision_trail.capture"
    """A device stored a segment of a pull request's decision trail: the trail, repo, pull request, segment
    number, trigger, size and redaction count. Also a session trail's first part and each gap in it (`kind`,
    `reason`); the parts of every turn have no entry of their own."""
    DECISION_TRAIL_READ = "decision_trail.read"
    """An auditor or platform owner read decision trails: the list (its filters and count), one trail's
    metadata, or its transcript (`what`: list, detail, content; session_list, session_detail, session_content
    for the trails of sessions; commit for a commit looked up)."""
    DECISION_TRAIL_PURGE = "decision_trail.purge"
    """The retention purge deleted the tenant's decision trails whose last segment is older than its
    `decision_trail_retention_days`: their ids, repos and pull requests. Or the session trails past theirs
    (`sessions`: their ids; `unlinked`: how many had no pull request and no commit)."""
    DECISION_TRAIL_DECLARE = "decision_trail.declare"
    """A person declared commits of a pull request: made without an agent, or why their trail is missing. The
    commits, the kind and the reason."""
    DECISION_TRAIL_MERGE = "decision_trail.merge"
    """A checked pull request was merged: what its commits rested on (a trail, a declaration, nothing), the
    setting that applied, and whether the branch policies were bypassed."""
    GIT_CONNECTION_CHANGE = "git_connection.change"
    """A Git host's organisation was connected, changed or removed for the decision trail check."""
    # The status page's incidents (TEMPA-131): home tenant only.
    INCIDENT_CREATE = "incident.create"
    INCIDENT_UPDATE = "incident.update"
    INCIDENT_NOTIFICATION_DRAFT = "incident.notification_draft"
    # The fleet of reporting installations (TEMPA-346, the cloud module): home tenant only.
    INSTALLATION_CREATE = "installation.create"
    INSTALLATION_TOKEN = "installation.token"
    """A new status report token for an installation (the old one stops working)."""
    INSTALLATION_REVOKE = "installation.revoke"
    """An operator drafted the customer e-mail of an incident (never sent by Tempa); details count the
    recipients, never list them."""
    TENANT_PARTNER_CHANGE = "tenant.partner_change"
    """An operator made a tenant a partner (or standard again), or attached a client to a partner or detached
    it (TEMPA-168); in the tenant, its partner(s) and the home tenant."""
    SIGNUP_ALLOWANCE_CHANGE = "signup.allowance_change"
    """An operator changed how many organisations an account may create through self-serve signup
    (TEMPA-105); home tenant only."""
    TENANT_PLAN_CHANGE = "tenant.plan_change"
    """A tenant was put on another plan of the catalogue (TEMPA-071): by an operator (in the tenant and the
    home tenant) or by its partner (in the client and the partner tenant), or by billing following the
    tenant's Stripe subscription (TEMPA-073, `by: billing`, in the tenant)."""
    # Billing through Stripe (TEMPA-073): in the tenant; Stripe ids and counts only, never card details.
    BILLING_CUSTOMER = "billing.customer"
    """The tenant got its Stripe customer (on its first checkout)."""
    BILLING_CHECKOUT = "billing.checkout"
    """A platform owner started a Stripe Checkout for a plan and interval (nothing is billed until paid)."""
    BILLING_PORTAL = "billing.portal"
    """A platform owner opened the Stripe customer portal (payment details, invoices, cancellation)."""
    BILLING_SUBSCRIPTION = "billing.subscription"
    """tempa-api took over the tenant's subscription from Stripe: its status, plan, interval or period end
    changed."""
    BILLING_SEATS = "billing.seats"
    """A month's seats (its active developers, at least the plan's minimum) were reported to Stripe."""
    BILLING_WEBHOOK = "billing.webhook"
    """A Stripe webhook event was processed for the tenant (TEMPA-077): its id, type and outcome."""
    BILLING_DUNNING = "billing.dunning"
    """The tenant's dunning state changed (TEMPA-077): a payment failed, the final notice, a suspension after
    the grace period (only when turned on), or a paid invoice that cleared it."""
    BILLING_CHANGE = "billing.change"
    """A plan change of the subscription (TEMPA-074): an upgrade at once, or a downgrade for the period end
    (and its application by the job)."""
    BILLING_CHANGE_WITHDRAW = "billing.change_withdraw"
    """A platform owner withdrew a downgrade that waited for the period end."""
    BILLING_CANCEL = "billing.cancel"
    """A platform owner cancelled the subscription at the period end."""
    BILLING_RESUME = "billing.resume"
    """A platform owner resumed a subscription that was to end at the period end."""
    BILLING_SEAT_RUN = "billing.seat_run"
    """Home tenant only: an operator ran the seat job by hand for a month; details count the outcomes."""
    # Partner tenants (TEMPA-168): recorded in the client and in the partner tenant.
    PARTNER_CLIENT_CREATE = "partner.client_create"
    PARTNER_CLIENT_SUSPEND = "partner.client_suspend"
    PARTNER_CLIENT_REACTIVATE = "partner.client_reactivate"
    PARTNER_CLIENT_EXPORT = "partner.client_export"
    PARTNER_CLIENT_BILLING = "partner.client_billing"
    """The partner billed one of its clients to itself (wholesale) or to the client (TEMPA-170)."""
    PARTNER_CLIENT_BRANDING = "partner.client_branding"
    """The partner set or removed its client's branding (#676): display name, colours, which images were set
    or removed (never their bytes)."""
    PARTNER_ACCESS_GRANT = "partner.access_grant"
    """The partner gave one of its own people a role in the client (`members.source = partner`)."""
    PARTNER_ACCESS_REVOKE = "partner.access_revoke"
    """A partner role in the client ended: revoked by the partner, the client's admins or an operator."""
    PARTNER_PERSON_REVOKE = "partner.person_revoke"
    """A partner revoked one of its people in every client (TEMPA-291): one entry in each client it touched
    and one in the partner tenant, with the counts of roles, devices and MCP connections ended."""
    PARTNER_DIRECTORY_REQUEST = "partner.directory_request"
    """The partner asked for an Entra directory for the client; an operator decides."""
    PARTNER_DIRECTORY_APPROVE = "partner.directory_approve"
    PARTNER_DIRECTORY_DENY = "partner.directory_deny"
    # Partner content (TEMPA-169).
    PARTNER_CONTENT_SETTINGS = "partner.content_settings"
    """The partner's default packs for new clients, its initial auto-publish choice or its forbidden words
    changed; in the partner tenant."""
    PARTNER_CLIENT_SETUP = "partner.client_setup"
    """A new client got its initial setup with the partner's default packs (a draft, published when the
    partner chose so); in the client and the partner tenant."""
    PARTNER_PACK_PROPOSE = "partner.pack_propose"
    """A partner admin proposed a version of the partner's pack to several clients (TEMPA-281); in the partner
    tenant, with the status per client (each draft is `library.propose` in its client)."""
    # MCP OAuth (TEMPA-092).
    MCP_CLIENT_REGISTER = "mcp.client_register"
    """An MCP client registered itself (dynamic client registration); in the home tenant, nobody signed in."""
    MCP_AUTHORIZE = "mcp.authorize"
    """A person allowed an MCP client to use Tempa as them in this tenant (the consent page)."""
    MCP_TOKEN_REVOKE = "mcp.token_revoke"
    """An MCP connection ended: revoked by its client (RFC 7009), or a reused refresh token or code."""
    MCP_TENANT_SWITCH = "mcp.tenant_switch"
    """An MCP connection moved to another of the person's tenants (TEMPA-093); in both tenants."""
    # Per-user sign-in to MCP servers (TEMPA-283): Tempa as the client; never a token in the details.
    MCP_SIGN_IN_CONNECT = "mcp.sign_in_connect"
    """A person signed in to a `per-user` MCP endpoint's server (endpoint, origin, scope, flow)."""
    MCP_SIGN_IN_DISCONNECT = "mcp.sign_in_disconnect"
    """A person's sign-in to an MCP endpoint ended: disconnected by them, or they left the tenant."""
    MCP_SIGN_IN_REFRESH_FAILED = "mcp.sign_in_refresh_failed"
    """The server refused to renew a person's sign-in; it needs a reconnect."""
    # The starter library (TEMPA-117): in the operator's home tenant for installation packs.
    LIBRARY_PUBLISH = "library.publish"
    """A library pack version was published (validated and stored for good)."""
    LIBRARY_YANK = "library.yank"
    """A library pack version was marked not installable, with the reason."""
    LIBRARY_VISIBILITY = "library.visibility"
    """A library pack's visibility changed (public, private)."""
    # Subscriptions (TEMPA-118): in the subscribing tenant.
    LIBRARY_SUBSCRIBE = "library.subscribe"
    """A tenant subscribed to a library pack on a node: a draft adds it to the config."""
    LIBRARY_UNSUBSCRIBE = "library.unsubscribe"
    """A tenant unsubscribed from a library pack: a draft removes it (or the pending subscription ended)."""
    LIBRARY_PROPOSE = "library.propose"
    """A newer version of a subscribed pack came in as an update proposal (a draft, never published)."""
    LIBRARY_PROPOSALS = "library.proposals"
    """Whether newer versions of a subscribed pack come in as update proposals was switched (TEMPA-098)."""
    # Export and forwarding (TEMPA-133).
    AUDIT_EXPORT = "audit.export"
    """A platform owner exported a page of the tenant's audit log (format, filters and the row count)."""
    AUDIT_FORWARDING_CHANGE = "audit.forwarding_change"
    """A platform owner set, changed or removed where the tenant's audit log is forwarded (kind, host, secret
    name; never a value)."""


CHAINED_FIELDS = ("tenant_id", "at", "actor", "action", "target", "node_path", "channel", "details")
"""What a row's hash covers, after `prev_hash`: the fields an exported row carries for verification."""


def chained_fields(row: AuditLog) -> dict[str, Any]:
    """The hashed fields of a row as JSON values: `at` in UTC, as `isoformat` writes it."""
    return {
        "tenant_id": row.tenant_id,
        "at": row.at.astimezone(UTC).isoformat(),
        "actor": row.actor,
        "action": row.action,
        "target": row.target,
        "node_path": row.node_path,
        "channel": row.channel,
        "details": row.details,
    }


def canonical(fields: dict[str, Any]) -> str:
    """The canonical JSON of the hashed fields: sorted keys, no spaces, UTF-8 as is (docs/audit.md)."""
    return json.dumps(
        {k: fields.get(k) for k in CHAINED_FIELDS}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def digest_fields(prev_hash: str, fields: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical(fields)).encode()).hexdigest()


def digest(prev_hash: str, row: AuditLog) -> str:
    return digest_fields(prev_hash, chained_fields(row))


def record(
    session: Session,
    *,
    tenant_id: str,
    actor: str,
    action: Action,
    target: str | None = None,
    node: Path | None = None,
    channel: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Append one entry. Runs in the caller's transaction; commit to make it durable.

    Without an explicit channel the request's channel is used (api, or mcp for calls from the MCP server).
    """
    session.execute(
        text("SELECT pg_advisory_xact_lock(:k, hashtext(:t))"), {"k": _CHAIN_LOCK, "t": tenant_id}
    )
    prev = (
        session.scalar(
            select(AuditLog.hash).where(AuditLog.tenant_id == tenant_id).order_by(AuditLog.id.desc()).limit(1)
        )
        or GENESIS
    )
    body = dict(details or {})
    if node is not None:
        body.setdefault("node", ".".join(node))
    row = AuditLog(
        tenant_id=tenant_id,
        at=datetime.now(UTC),
        actor=actor,
        action=str(action),
        target=target,
        node_path=ltree_path(node) if node else None,
        channel=channel or current_channel.get(),
        details=body,
        prev_hash=prev,
    )
    row.hash = digest(prev, row)
    session.add(row)
    session.flush()
    return row


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    checked: int
    broken_at: int | None = None
    reason: str | None = None
    tenant_id: str | None = None
    """The tenant whose chain is broken."""
    tenants: int = field(default=0, compare=False)
    """How many tenants' chains were checked (for the report)."""


def _broken(expected: str, row: AuditLog) -> str | None:
    """Why a row does not continue the chain from `expected`, or None when it does."""
    if row.prev_hash != expected:
        return "prev_hash does not match the previous row"
    if digest(expected, row) != row.hash:
        return "row content does not match its hash"
    return None


def verify(session: Session) -> VerifyResult:
    """Check every tenant's chain the session can see: under row-level security that is the bound tenant's
    only, in the system context (`python -m tempa_api.audit verify`) all of them."""
    prev: dict[str, str] = {}
    checked = 0
    for row in session.scalars(select(AuditLog).order_by(AuditLog.id)).yield_per(500):
        reason = _broken(prev.get(row.tenant_id, GENESIS), row)
        if reason:
            return VerifyResult(False, checked, row.id, reason, row.tenant_id, len(prev))
        prev[row.tenant_id] = row.hash
        checked += 1
    return VerifyResult(True, checked, tenants=len(prev))


def verify_range(session: Session, tenant_id: str, first: int, last: int) -> VerifyResult:
    """Check one tenant's chain from row `first` to row `last` (ids, both included): every row in between,
    linked to the row before `first` (or the genesis), so a row removed just before `first` breaks it too."""
    tenant = AuditLog.tenant_id == tenant_id
    before = select(AuditLog.hash).where(tenant, AuditLog.id < first).order_by(AuditLog.id.desc()).limit(1)
    expected = session.scalar(before) or GENESIS
    rows = select(AuditLog).where(tenant, AuditLog.id >= first, AuditLog.id <= last).order_by(AuditLog.id)
    checked = 0
    for row in session.scalars(rows).yield_per(500):
        reason = _broken(expected, row)
        if reason:
            return VerifyResult(False, checked, row.id, reason, tenant_id, 1)
        expected = row.hash
        checked += 1
    return VerifyResult(True, checked, tenants=1)
