"""Mirrors a config version's tree (nodes and repos) into the database, for scoping and joins."""

import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tempa_api.auth.principal import Path
from tempa_api.db.models import Node, Repo, Tenant
from tempa_api.db.types import to_ltree_label
from tempa_api.profile.repo import normalize_remote
from tempa_api.services.tenant_settings import ConfigOwnedSettings
from tempa_config.model import ConfigModel


def ltree_path(path: list[str] | tuple[str, ...]) -> str:
    return ".".join(to_ltree_label(p) for p in path)


def node_paths(session: Session, tenant_id: str) -> dict[uuid.UUID, Path]:
    """Node id → path of node keys from the tenant down."""
    rows = session.execute(select(Node.id, Node.key, Node.parent_id).where(Node.tenant_id == tenant_id)).all()
    by_id = {r.id: (r.key, r.parent_id) for r in rows}
    paths: dict[uuid.UUID, Path] = {}

    def path_of(node_id: uuid.UUID) -> Path:
        if node_id not in paths:
            key, parent = by_id[node_id]
            paths[node_id] = (*path_of(parent), key) if parent else (key,)
        return paths[node_id]

    for node_id in by_id:
        path_of(node_id)
    return paths


def sync_tree(session: Session, model: ConfigModel) -> None:
    tenant_id = model.tenant.id
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        tenant = Tenant(id=tenant_id, name=model.tenant.name, settings={})
        session.add(tenant)
    tenant.name = model.tenant.name
    # `tenants.settings` holds only what the config repo owns (TEMPA-052), so a publish replaces it whole; the
    # platform's keys (config source, Entra directories, ...) are in `platform_settings`, never touched here.
    tenant.settings = ConfigOwnedSettings(
        profile_ttl_seconds=model.tenant.profile_ttl_seconds,
        retention_days=model.tenant.retention_days,
        default_node=model.tenant.default_node,
    ).model_dump()
    session.flush()

    existing = {n.key: n for n in session.scalars(select(Node).where(Node.tenant_id == tenant_id))}
    by_key: dict[str, Node] = {}
    for node_def in model.nodes.values():  # parents come before children
        node = existing.pop(node_def.id, None) or Node(tenant_id=tenant_id, key=node_def.id)
        node.kind = node_def.kind
        node.name = node_def.name
        node.path = ltree_path(node_def.path)
        node.parent_id = by_key[node_def.parent].id if node_def.parent else None
        session.add(node)
        session.flush()
        by_key[node_def.id] = node
    for gone in existing.values():
        session.delete(gone)

    session.execute(delete(Repo).where(Repo.tenant_id == tenant_id))
    for node_def in model.nodes.values():
        for remote in node_def.repos:
            normalized = normalize_remote(remote)
            if normalized:
                session.add(
                    Repo(tenant_id=tenant_id, node_id=by_key[node_def.id].id, normalized_remote=normalized)
                )
    session.flush()
