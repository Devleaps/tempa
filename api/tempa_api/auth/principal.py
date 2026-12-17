"""Who is calling, and what they may do where. Roles bind to a node and apply to its whole subtree."""

import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


class Permission(StrEnum):
    TREE_READ = "tree.read"
    PROFILE_READ = "profile.read"
    AUDIT_READ = "audit.read"
    KPI_READ = "kpi.read"
    DEVICE_READ = "device.read"
    DEVICE_REVOKE = "device.revoke"
    CONFIG_READ = "config.read"
    CONFIG_ROLLBACK = "config.rollback"
    CONFIG_EDIT = "config.edit"
    """Create, change, rebase and discard config drafts (TEMPA-084); checked on the tenant node."""
    CONFIG_EDIT_CONTENT = "config.edit_content"
    """Start a config draft, change its standards, skills, commands and subagents and nothing else (not the
    tree, settings, policies or MCP endpoints), rebase it, and discard a draft one started (TEMPA-280);
    checked on the tenant node, where those assets live (standards owners, platform owners). Never publishes;
    approving stays `config.approve`, and never for a draft one changed."""
    CONFIG_PUBLISH = "config.publish"
    """Publish a config draft as the live version (TEMPA-084); checked on the tenant node. Platform owners
    only for now; approvals per level are TEMPA-088."""
    CONFIG_TOKENS = "config.tokens"
    """Create, list and revoke the tenant's config tokens for CI (TEMPA-083); checked on the tenant node
    (platform_owner). Its own permission since TEMPA-238 (it was `tenant.secrets`): a config token may do no
    more than `config.edit` and `config.publish`, so `tempa config token` works from a device login."""
    CONFIG_APPROVE = "config.approve"
    """Approve a config draft (TEMPA-088) whose changes lie at or below a node the role is bound to: platform
    owners, node admins, team leads and standards owners. Never one's own draft."""
    KILL_LIST_WRITE = "kill_list.write"
    CONFIG_KILL_SWITCH = "config.kill_switch"
    """Engage and release a kill switch (TEMPA-091) on a node and its subtree, or on the tenant node for the
    whole tenant: platform owners anywhere, node admins in their subtree."""
    WORK_READ = "work.read"
    """The work board of a subtree; without it a viewer sees only their own work (TEMPA-036)."""
    TENANT_SETTINGS = "tenant.settings"
    """Read and change the tenant's platform settings (TEMPA-052); checked on the tenant node."""
    MEMBER_READ = "member.read"
    """Who holds which role on a node, and the node's pending invites (TEMPA-064)."""
    MEMBER_WRITE = "member.write"
    """Grant and revoke manual roles and invite people, never above one's own permissions (TEMPA-064)."""
    TENANT_EXPORT = "tenant.export"
    """Download all of the tenant's data (TEMPA-055, GDPR); checked on the tenant node (platform_owner)."""
    EVIDENCE_READ = "evidence.read"
    """Read the evidence report on AI use and governance (TEMPA-134, TEMPA-288); checked on the tenant node
    (platform_owner, auditor). The report only: the full data export stays `tenant.export`."""
    DOMAIN_MANAGE = "domain.manage"
    """Claim, verify and remove the tenant's e-mail domains and set their join policy (TEMPA-065); checked on
    the tenant node (platform_owner)."""
    TENANT_SECRETS = "tenant.secrets"
    """List (metadata only), set, delete and generate the tenant's secrets (TEMPA-053); checked on the tenant
    node (platform_owner)."""
    DECISION_TRAIL_READ = "decision_trail.read"
    """Read the decision trails, the agent's complete history per pull request (#678); checked on the tenant
    node (platform_owner, auditor). Team leads, node admins and developers never get it, not even for their
    own pull requests; every read is audited."""
    PARTNER_MANAGE = "partner.manage"
    """A partner tenant's clients (TEMPA-168): create, list, suspend, reactivate and export them, and give the
    partner's own people roles in them; checked on the tenant node (partner_admin, platform_owner), and only
    in a tenant an operator made a partner."""


P = Permission
ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "platform_owner": frozenset(Permission),
    "node_admin": frozenset(
        {
            P.TREE_READ,
            P.PROFILE_READ,
            P.AUDIT_READ,
            P.KPI_READ,
            P.DEVICE_READ,
            P.DEVICE_REVOKE,
            P.CONFIG_READ,
            P.CONFIG_APPROVE,
            P.CONFIG_KILL_SWITCH,
            P.WORK_READ,
            P.MEMBER_READ,
            P.MEMBER_WRITE,
        }
    ),
    "team_lead": frozenset(
        {
            P.TREE_READ,
            P.PROFILE_READ,
            P.KPI_READ,
            P.DEVICE_READ,
            P.CONFIG_READ,
            P.CONFIG_APPROVE,
            P.WORK_READ,
            P.MEMBER_READ,
        }
    ),
    "standards_owner": frozenset(
        {P.TREE_READ, P.PROFILE_READ, P.CONFIG_READ, P.CONFIG_EDIT_CONTENT, P.CONFIG_APPROVE}
    ),
    "auditor": frozenset(
        {
            P.TREE_READ,
            P.PROFILE_READ,
            P.AUDIT_READ,
            P.KPI_READ,
            P.CONFIG_READ,
            P.MEMBER_READ,
            P.EVIDENCE_READ,
            P.DECISION_TRAIL_READ,
        }
    ),
    "developer": frozenset(),
    # A partner tenant's client management (TEMPA-168); means nothing in a tenant that is not a partner.
    "partner_admin": frozenset({P.PARTNER_MANAGE}),
}
CONFIG_TOKEN_ROLE = "config_token"
TOKEN_ROLES: dict[str, frozenset[Permission]] = {
    CONFIG_TOKEN_ROLE: frozenset({P.CONFIG_READ, P.CONFIG_EDIT, P.CONFIG_PUBLISH}),
}
"""What a token for a machine may do (TEMPA-083): a config token validates, drafts and publishes the config of
its tenant, nothing else. Not in ROLE_PERMISSIONS, so no person can be given it and nobody can assign it."""


DEVICE_WITHHELD: frozenset[Permission] = frozenset(
    {
        P.TENANT_SECRETS,
        P.MEMBER_WRITE,
        P.TENANT_SETTINGS,
        P.DOMAIN_MANAGE,
        P.TENANT_EXPORT,
        P.EVIDENCE_READ,
        P.DECISION_TRAIL_READ,
    }
)
"""What a device token (`tempa login`, `via="device"`) never gets, whatever the roles (TEMPA-238): the
tenant's secrets, granting roles and inviting, the tenant's settings (login policy, plan and billing, config
source, audit forwarding, usage), its e-mail domains, a full data export and the evidence report (it needed
`tenant.export` before TEMPA-288, so it stays in the browser). A token on a laptop can be stolen
or phished; these stay with a sign-in in the browser. Operator rights never came with a device token
(`auth/deps.py`). What a coding agent and the CLI use stays: profile, decide, telemetry, the config commands
(`config.edit`, `config.publish`, `config.tokens`), the partner's pack publishing (`partner.manage`) and
reading members, devices, the audit log and KPIs."""


TENANT_NODE_ONLY: frozenset[Permission] = frozenset({P.EVIDENCE_READ, P.DECISION_TRAIL_READ})
"""Permissions a role bound below the tenant node never uses, because they are checked on the tenant node
only. Handing out a role below the tenant node does not need them (`Principal.may_assign`): a node admin keeps
giving auditors in their subtree, while only a holder of `evidence.read` and `decision_trail.read` (#678)
makes an auditor of the whole tenant (TEMPA-288). Only these two, so no other role becomes assignable."""


def role_permissions(role: str) -> frozenset[Permission]:
    return ROLE_PERMISSIONS.get(role) or TOKEN_ROLES.get(role, frozenset())


CLIENT_ROLES = tuple(role for role in ROLE_PERMISSIONS if role != "partner_admin")
"""The roles a partner may give its people in a client: a client is never a partner itself (one level)."""

Path = tuple[str, ...]
"""Node ids from the tenant down, for example ("devleaps", "opco-nl", "team-platform")."""


def is_within(path: Path, scope: Path) -> bool:
    return path[: len(scope)] == scope


@dataclass(frozen=True)
class Binding:
    path: Path
    role: str


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    tenant_id: str
    email: str
    name: str | None = None
    bindings: tuple[Binding, ...] = ()
    via: Literal["entra", "device", "config_token"] = "entra"
    device_id: uuid.UUID | None = None
    default_node: str | None = None
    groups: frozenset[str] = field(default_factory=frozenset)
    operator: bool = False
    """One of the installation's operators (TEMPA-055, `tenancy.is_operator`): may use `/v1/operator/...`.
    An installation flag, not a role: it grants nothing inside a tenant."""
    operator_refused: str | None = None
    """Why one of `TEMPA_OPERATORS` is no operator for this request (TEMPA-173: the sign-in did not prove
    MFA), with the fix; None otherwise. `/v1/me` and the 403 of the operator routes say it."""
    auth_contexts: frozenset[str] = field(default_factory=frozenset)
    """The Entra authentication contexts (`acrs`) the sign-in satisfied, for the operators' step-up."""
    account_id: uuid.UUID | None = None
    """The person across tenants (TEMPA-060); None for a user from before accounts."""
    signin_tenant: str | None = None
    """The tenant the login itself belongs to (its Entra directory's, or the device token's). Differs from
    `tenant_id` when the person switched to another of their tenants (TEMPA-066)."""
    login_provider: str | None = None
    """How the caller signed in (TEMPA-067): `entra`, `google`, `github`, `email`; for a device token the
    login that connected the device (None for a device from before TEMPA-067)."""
    login_mfa: bool = False
    """The login provider proved multi-factor authentication for this sign-in (TEMPA-067)."""

    @property
    def actor(self) -> str:
        """How the principal appears in the audit log."""
        return self.email

    def withheld(self, permission: Permission) -> bool:
        """Whether this caller's kind of token may never use `permission`, whatever its roles (TEMPA-238)."""
        return self.via == "device" and permission in DEVICE_WITHHELD

    def granted(self, role: str) -> frozenset[Permission]:
        """What `role` lets this caller do: a device token gets the role's permissions without the ones a
        stolen laptop token must not have (`DEVICE_WITHHELD`)."""
        held = role_permissions(role)
        return held - DEVICE_WITHHELD if self.via == "device" else held

    def can(self, permission: Permission, path: Path) -> bool:
        return any(permission in self.granted(b.role) and is_within(path, b.path) for b in self.bindings)

    def scopes(self, permission: Permission) -> list[Path]:
        """The top-most subtrees where the principal has the permission (no scope nested in another)."""
        paths = sorted({b.path for b in self.bindings if permission in self.granted(b.role)}, key=len)
        top: list[Path] = []
        for path in paths:
            if not any(is_within(path, t) for t in top):
                top.append(path)
        return top

    def permissions_at(self, path: Path) -> frozenset[Permission]:
        """Everything the principal may do on the node at `path`: its roles there and on every ancestor."""
        return frozenset(p for b in self.bindings if is_within(path, b.path) for p in self.granted(b.role))

    def may_assign(self, role: str, path: Path) -> bool:
        """May the principal grant, revoke or invite `role` on the node at `path` (TEMPA-064)? Only with
        `member.write` there, and only a role that does not exceed what the principal may do there itself: a
        node admin never hands out platform_owner, nor anything outside their subtree."""
        held = self.permissions_at(path)
        if Permission.MEMBER_WRITE not in held or role not in ROLE_PERMISSIONS:
            return False
        needed = ROLE_PERMISSIONS[role]
        if len(path) > 1:
            needed -= TENANT_NODE_ONLY
        return needed <= held

    def assignable_roles(self, path: Path) -> list[str]:
        """The roles `may_assign` allows on the node at `path`, in the order of the role table."""
        return [role for role in ROLE_PERMISSIONS if self.may_assign(role, path)]

    def is_admin(self) -> bool:
        return any(self.granted(b.role) for b in self.bindings)
