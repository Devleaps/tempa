"""Users, their role bindings and the principal they act as."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.entra import EntraClaims, entra_identity
from tempa_api.auth.principal import Binding, Principal
from tempa_api.config import Settings
from tempa_api.db.models import Member, Node, Tenant, User
from tempa_api.services import tenant_settings
from tempa_api.services.accounts import sign_in
from tempa_api.services.config import live_model
from tempa_api.services.memberships import manual_nodes
from tempa_api.services.profiles import forget_profiles
from tempa_api.services.tree import node_paths
from tempa_config.model import ConfigModel


@dataclass(frozen=True)
class RoleChange:
    added: frozenset[tuple[str, str]]
    """(node id, role) pairs."""
    removed: frozenset[tuple[str, str]]

    def __bool__(self) -> bool:
        return bool(self.added or self.removed)


def ensure_tenant(session: Session, tenant_id: str) -> Tenant:
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        tenant = Tenant(id=tenant_id, name=tenant_id, settings={})
        session.add(tenant)
        session.flush()
    return tenant


def sync_entra_user(
    session: Session, tenant_id: str, claims: EntraClaims, *, email_verified: bool = False
) -> tuple[User, RoleChange]:
    """Sign the Entra user in to `tenant_id` (the tenant the sign-in's directory maps to, see
    `tempa_api.tenancy`; only that tenant reads the directory's groups) through the provider-neutral sign-in
    (identity → account → user, TEMPA-060), and replace their config-sourced role bindings from the Entra
    groups in the token. `email_verified`: `signin_tenant.entra_email_verified` (TEMPA-061).

    Only `source = config` rows are replaced: roles granted in Tempa (`manual`, TEMPA-064) are never touched,
    and a default team that came with a manual role stays unless the config names one."""
    ensure_tenant(session, tenant_id)
    user = sign_in(session, entra_identity(claims, email_verified=email_verified), tenant_id).user
    return user, sync_group_roles(session, tenant_id, user, claims.groups)


def group_bindings(model: ConfigModel, groups: Iterable[str]) -> tuple[set[tuple[str, str]], str | None]:
    """The (node id, role) pairs the config's `groups` bindings give members of `groups`, and the first node
    a binding marks as their default team. Pure."""
    member_of = set(groups)
    wanted: set[tuple[str, str]] = set()
    default_node: str | None = None
    for node in model.nodes.values():
        for binding in node.groups:
            if binding.id in member_of:
                wanted.add((node.id, binding.role))
                if binding.default and default_node is None:
                    default_node = node.id
    return wanted, default_node


def sync_group_roles(session: Session, tenant_id: str, user: User, groups: Iterable[str]) -> RoleChange:
    """Replace the user's role bindings from groups (`source = config`) with what the live config's `groups`
    bindings give `groups`: an Entra sign-in's groups, or the installation's OIDC provider's (TEMPA-336).
    Roles granted in Tempa are never touched. The session works in `tenant_id`."""
    wanted: set[tuple[str, str]] = set()
    default_node: str | None = None
    live = live_model(session, tenant_id)
    if live is not None:
        wanted, default_node = group_bindings(live[1], groups)

    nodes = {n.key: n.id for n in session.scalars(select(Node).where(Node.tenant_id == tenant_id))}
    keys = {v: k for k, v in nodes.items()}
    current = {
        (keys[m.node_id], m.role)
        for m in session.scalars(select(Member).where(Member.user_id == user.id, Member.source == "config"))
        if m.node_id in keys
    }
    wanted = {(n, r) for n, r in wanted if n in nodes}
    if wanted != current:
        session.execute(delete(Member).where(Member.user_id == user.id, Member.source == "config"))
        for node_key, role in sorted(wanted):
            session.add(Member(user_id=user.id, node_id=nodes[node_key], role=role, source="config"))
    if default_node:
        user.default_node_id = nodes.get(default_node)
    elif user.default_node_id is not None and user.default_node_id not in manual_nodes(session, user):
        user.default_node_id = None
    session.flush()
    return RoleChange(added=frozenset(wanted - current), removed=frozenset(current - wanted))


def group_roles_apply(settings: Settings, provider: str | None, tenant_id: str) -> bool:
    """Whether a principal of this login carries the roles from groups (`source = config`): an Entra login,
    whose sign-ins replace them, or the installation's OIDC provider in the home tenant when it sends groups
    (TEMPA-336). Every other login (Google, GitHub, an e-mail link) never re-syncs them, so it would keep
    them after the person left the group (TEMPA-212)."""
    if provider == "entra":
        return True
    return provider == "oidc" and settings.oidc_group_roles(tenant_id)


def principal_for(
    session: Session,
    settings: Settings,
    user: User,
    *,
    via: str = "entra",
    device_id: uuid.UUID | None = None,
    groups: frozenset[str] = frozenset(),
    signin_tenant: str | None = None,
    bootstrap: bool = False,
    config_roles: bool = True,
) -> Principal:
    """`bootstrap`: the caller vouches that this is an Entra sign-in whose directory may name the tenant's
    bootstrap admins (`tenancy.bootstrap_applies`); every other principal never gets that binding.

    `config_roles=False` (TEMPA-212): a login that is not Microsoft Entra (Google, GitHub, an e-mail link, or
    a device or MCP connection one of those approved) does not carry the roles that come from Entra groups
    (`source = config`): only an Entra sign-in re-syncs them, so another login would keep them after the
    person left the group (or the company)."""
    paths = node_paths(session, user.tenant_id)
    members = select(Member).where(Member.user_id == user.id)
    if not config_roles:
        members = members.where(Member.source != "config")
    bindings = {
        Binding(path=paths[m.node_id], role=m.role) for m in session.scalars(members) if m.node_id in paths
    }
    if (
        bootstrap
        and user.email.lower() in tenant_settings.load(session, settings, user.tenant_id).bootstrap_admins
    ):
        # Bootstrap admins own their tenant before any config (and its Entra groups) is published. They are a
        # tenant setting (TEMPA-052): only the home tenant falls back to TEMPA_BOOTSTRAP_ADMINS. Like
        # operators (TEMPA-055) they need an interactive Entra sign-in through a directory of that tenant (for
        # the home tenant: the installation's own): an address from Google, GitHub or another directory proves
        # nothing here, and device tokens and switched tenants never get it (TEMPA-062).
        bindings.add(Binding(path=(user.tenant_id,), role="platform_owner"))
    default = paths.get(user.default_node_id) if user.default_node_id else None
    return Principal(
        user_id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        name=user.name,
        bindings=tuple(sorted(bindings, key=lambda b: (b.path, b.role))),
        via="device" if via == "device" else "entra",
        device_id=device_id,
        default_node=default[-1] if default else None,
        groups=groups,
        account_id=user.account_id,
        signin_tenant=signin_tenant or user.tenant_id,
    )


def record_role_changes(
    session: Session, user: User, changes: RoleChange, *, actor: str = "entra-sync"
) -> None:
    """Audit a sync's role changes (`entra-sync`, or `oidc-sync` for the OIDC provider's groups)."""
    if not changes:
        return
    forget_profiles(session, user_id=user.id)  # the default team may have moved
    audit.record(
        session,
        tenant_id=user.tenant_id,
        actor=actor,
        action=audit.Action.ROLE_CHANGE,
        target=user.email,
        details={
            "added": [f"{role}@{node}" for node, role in sorted(changes.added)],
            "removed": [f"{role}@{node}" for node, role in sorted(changes.removed)],
        },
    )
