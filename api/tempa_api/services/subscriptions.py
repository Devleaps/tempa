"""Library pack subscriptions (TEMPA-118): a tenant subscribes to a library pack (TEMPA-117) on a node, pins a
version, and gets newer versions as update proposals.

**How a pack enters the config.** It is materialised into the tenant's own config tree, through a draft
(TEMPA-084), so the config stays the one truth and every existing path (validator, resolver, preview, diff,
rollback, Git) works on it unchanged:

- `packs/<pack id>/` holds the pack version's files verbatim, plus `pack.lock`: the pack, version, publisher,
  the version's bundle id, the node, every file's sha256 and the MCP template values the subscriber gave. The
  validator (`tempa_config.loader.Loader.load_packs`) loads the pack's assets from there under their own names
  and refuses any file that differs from the lock: pack files change only through a pack update.
- The node's own `settings` add the pack's assets (`standards: {add: [...]}` and so on), like any asset of the
  config, so the resolver needs nothing new and the admin can still set modes or drop an item. Optionally the
  pack's default settings are adopted for keys the node does not set yet.

**Subscribe** creates that draft; a managed tenant reviews and publishes it, a Git tenant downloads it as an
archive and commits it (publishing is refused with the pull request action). **Unsubscribe** is a draft that
removes the folder and the settings. **Update proposals**: per active subscription whose pin is behind the
newest installable version, one open draft "Update <pack> to <version>" with the changelog; never published
by Tempa, never two at a time; yanked versions are never proposed.

`library_subscriptions` records the intent (node, who, proposals on or off, the drafts); its status follows
the live config (`reconcile`): `pending` until the pack is live, `active`, `unsubscribing`, `ended`. The
library is read through the caller's tenant session, so row-level security decides which packs it may
subscribe to (public ones, its partner's `partner_clients` ones, never another tenant's private ones).

The pure helpers (materialising, the lock, settings edits) have no I/O.
"""

import asyncio
import copy
import logging
import re
import uuid
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import (
    ConfigDraft,
    ConfigVersion,
    LibraryBlob,
    LibraryPack,
    LibraryPackVersion,
    LibrarySubscription,
    Tenant,
)
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.services import drafts, library, tenant_list, tenant_settings
from tempa_api.services.config import live_model
from tempa_api.services.config_store import Bundle, BundleError, BundleFile, blob_hash
from tempa_api.services.drafts import DraftError
from tempa_config.model import (
    COLLECTION_KEYS,
    PACK_KINDS,
    PACK_LOCK,
    PACKS_DIR,
    PERMISSIONS_KEY,
    PLACEHOLDER,
    PLACEHOLDER_VALUE,
    ConfigModel,
    fill_template,
    public_host,
)
from tempa_config.pack import semver_key
from tempa_config.yaml_lines import safe_load

log = logging.getLogger(__name__)

PROPOSER = "tempa:library"
"""The actor of update proposals the periodic job and a new pack version make."""
LOCK_HEADER = (
    "# Written by Tempa (TEMPA-118): the library pack {pack} {version}, subscribed on {node}.\n"
    "# Do not edit anything under this folder: a new version comes as an update proposal.\n"
)


# --- a pack version's files ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class PackContent:
    """A library pack version as Tempa materialises it: its files and what they hold."""

    pack_id: str
    version: str
    publisher: str
    bundle_id: str
    files: tuple[BundleFile, ...]
    contents: dict[str, list[str]]
    """The asset names by settings key (`pack.yaml` contents)."""
    defaults: dict[str, Any]
    """`defaults.settings` of `pack.yaml` (may be empty)."""
    placeholders: dict[str, list[str]] = field(default_factory=dict)
    """Per MCP template, its placeholders."""
    changelog: tuple[dict[str, Any], ...] = ()


def pack_content(session: Session, pack: LibraryPack, row: LibraryPackVersion) -> PackContent:
    """Read a version's files (one query for the blobs, checked against their hashes)."""
    hashes = {entry["blob"] for entry in row.manifest.values()}
    blobs = {
        b.hash: b
        for b in session.scalars(
            select(LibraryBlob).where(LibraryBlob.pack_id == row.pack_id, LibraryBlob.hash.in_(hashes))
        )
    }
    files: list[BundleFile] = []
    for path, entry in sorted(row.manifest.items()):
        blob = blobs.get(entry["blob"])
        if blob is None:
            raise ValueError(f"library pack {row.pack_id} {row.version} names a missing blob")
        data = zlib.decompress(blob.data)
        if blob_hash(data) != blob.hash:
            raise ValueError(f"library blob {blob.hash} does not match its content")
        files.append(BundleFile(path, data, entry["mode"]))
    return content_of(Bundle.of(files), row.pack, library.publisher_of(pack))


def content_of(bundle: Bundle, manifest: Mapping[str, Any], publisher: str) -> PackContent:
    """A pack version's content from its files and its loaded `pack.yaml` (pure)."""
    placeholders: dict[str, list[str]] = {}
    for item in bundle.files:
        if re.fullmatch(r"mcp/[^/]+\.yaml", item.path):
            loaded = safe_load(item.data.decode("utf-8")) or {}
            placeholders[item.path[4:-5]] = sorted((loaded.get("placeholders") or {}).keys())
    contents = {kind: list((manifest.get("contents") or {}).get(kind) or []) for kind in PACK_KINDS}
    defaults = ((manifest.get("defaults") or {}).get("settings")) or {}
    return PackContent(
        pack_id=str(manifest["id"]),
        version=str(manifest["version"]),
        publisher=publisher,
        bundle_id=bundle.id,
        files=bundle.files,
        contents=contents,
        defaults=dict(defaults),
        placeholders=placeholders,
        changelog=tuple(manifest.get("changelog") or ()),
    )


# --- pure: the lock, materialising, settings ----------------------------------------------------------------


def check_values(content: PackContent, values: Mapping[str, Mapping[str, str]]) -> dict[str, dict[str, str]]:
    """The subscriber's MCP template values, checked: known templates and placeholders only, safe characters,
    and a filled URL on a public host. DraftError 422 otherwise."""
    checked: dict[str, dict[str, str]] = {}
    for template, given in values.items():
        if template not in content.placeholders:
            raise DraftError(422, f"mcp_values: {content.pack_id} has no MCP template '{template}'")
        for key, value in given.items():
            if key not in content.placeholders[template]:
                raise DraftError(422, f"mcp_values.{template}: the template has no placeholder '{key}'")
            if not PLACEHOLDER_VALUE.match(value):
                raise DraftError(
                    422, f"mcp_values.{template}.{key}: letters, digits and . _ ~ : - only (a host or a name)"
                )
        checked[template] = dict(given)
    for template, given in checked.items():
        source = next(f for f in content.files if f.path == f"mcp/{template}.yaml")
        url = (safe_load(source.data.decode("utf-8")) or {}).get("url", "")
        if set(PLACEHOLDER.findall(url)) <= set(given):
            problem = public_host(fill_template(url, given))
            if problem is not None:
                raise DraftError(422, f"mcp_values.{template}: {problem}")
    return checked


def filled(content: PackContent, values: Mapping[str, Mapping[str, str]]) -> dict[str, list[str]]:
    """The pack's assets by settings key that a node can use: every asset, and the MCP templates whose
    placeholders all have a value."""
    names = {kind: list(content.contents.get(kind, [])) for kind in PACK_KINDS}
    names["mcp"] = [
        n for n in names["mcp"] if set(content.placeholders.get(n, [])) <= set(values.get(n, {}).keys())
    ]
    return names


def render_lock(content: PackContent, node: str, values: Mapping[str, Mapping[str, str]]) -> bytes:
    """`packs/<id>/pack.lock`: what Tempa materialised, for the validator to check the folder against."""
    body: dict[str, Any] = {
        "pack": content.pack_id,
        "version": content.version,
        "publisher": content.publisher,
        "bundle": content.bundle_id,
        "node": node,
        "files": {f.path: f.blob for f in content.files},
    }
    if values:
        body["mcp_values"] = {k: dict(v) for k, v in sorted(values.items())}
    header = LOCK_HEADER.format(pack=content.pack_id, version=content.version, node=node)
    return (header + yaml.safe_dump(body, sort_keys=False, width=1000)).encode()


def materialise(content: PackContent, node: str, values: Mapping[str, Mapping[str, str]]) -> list[BundleFile]:
    """The pack's files under `packs/<id>/`, verbatim, and its lock."""
    prefix = f"{PACKS_DIR}/{content.pack_id}/"
    files = [BundleFile(prefix + f.path, f.data, f.mode) for f in content.files]
    files.append(BundleFile(prefix + PACK_LOCK, render_lock(content, node, values)))
    return files


def without_pack(files: Iterable[BundleFile], pack_id: str) -> dict[str, BundleFile]:
    prefix = f"{PACKS_DIR}/{pack_id}/"
    return {f.path: f for f in files if not f.path.startswith(prefix)}


def lock_of(files: Mapping[str, BundleFile], pack_id: str) -> dict[str, Any]:
    """The pack's lock in a tree as loaded YAML ({} when it has none)."""
    item = files.get(f"{PACKS_DIR}/{pack_id}/{PACK_LOCK}")
    if item is None:
        return {}
    loaded = safe_load(item.data.decode("utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _items(setting: Mapping[str, Any]) -> list[str]:
    return [*(setting.get("add") or []), *(setting.get("bundles") or [])]


def add_assets(
    settings: Mapping[str, Any], names: Mapping[str, Sequence[str]], defaults: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """A node's settings with the pack's assets added. `defaults` (the pack's default settings, adopted):
    a key the node does not set takes the pack's setting with its mode; permissions merge; anything the node
    sets already stays as it is. A pack asset the node removed explicitly is no longer removed."""
    out: dict[str, Any] = copy.deepcopy(dict(settings))
    for key, value in (defaults or {}).items():
        if key not in out:
            out[key] = copy.deepcopy(value)
        elif key == PERMISSIONS_KEY and isinstance(out[key], dict) and isinstance(value, dict):
            for kind in ("allow", "ask", "deny"):
                merged = [*(out[key].get(kind) or [])]
                merged += [r for r in value.get(kind) or [] if r not in merged]
                if merged:
                    out[key][kind] = merged
    for kind in PACK_KINDS:
        items = list(names.get(kind) or [])
        if not items:
            continue
        current = out.get(kind)
        if not isinstance(current, dict):
            out[kind] = {"mode": "extendable", "add": items}
            continue
        key = "bundles" if kind == "policies" and "bundles" in current else "add"
        have = _items(current)
        current[key] = [*(current.get(key) or []), *(n for n in items if n not in have)]
        if current.get("remove"):
            current["remove"] = [n for n in current["remove"] if n not in items]
            if not current["remove"]:
                del current["remove"]
    return out


def remove_assets(settings: Mapping[str, Any], names: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """A node's settings without the pack's assets; a setting left with nothing but its mode by that goes."""
    out: dict[str, Any] = copy.deepcopy(dict(settings))
    for kind in PACK_KINDS:
        items = set(names.get(kind) or [])
        current = out.get(kind)
        if not items or not isinstance(current, dict):
            continue
        removed = False
        for key in ("add", "bundles"):
            if key in current:
                kept = [n for n in current[key] or [] if n not in items]
                removed = removed or len(kept) != len(current[key] or [])
                current[key] = kept
        if removed and not any(current.get(k) for k in ("add", "bundles", "remove")):
            del out[kind]
    return out


def _render_settings(settings: Mapping[str, Any]) -> str:
    if not settings:
        return ""
    lines = ["settings:"]
    for key, value in settings.items():
        dumped = yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=1_000_000).strip()
        lines.append(f"  {key}: {dumped}")
    return "\n".join(lines) + "\n"


def settings_of(text: str) -> dict[str, Any]:
    loaded = safe_load(text) or {}
    settings = loaded.get("settings") if isinstance(loaded, dict) else None
    return dict(settings) if isinstance(settings, dict) else {}


def replace_settings(text: str, settings: Mapping[str, Any]) -> str:
    """The node file with its top-level `settings:` block replaced (one line per key, flow style, as in the
    examples); everything else in the file, comments included, stays as it is."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if re.match(r"settings\s*:", line)), None)
    block = _render_settings(settings)
    if start is None:
        if not block:
            return text
        return text + ("" if not text or text.endswith("\n") else "\n") + block
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0] in " \t"):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return "".join(lines[:start]) + block + "".join(lines[end:])


def changelog_text(content: PackContent, since: str | None) -> str:
    """The changelog entries newer than `since` (all with None), newest first, as Markdown."""
    out: list[str] = []
    for entry in content.changelog:
        version = str(entry.get("version", ""))
        if since is not None and semver_key(version) <= semver_key(since):
            continue
        date = f" ({entry['date']})" if entry.get("date") else ""
        out.append(f"## {version}{date}")
        out += [f"- {change}" for change in entry.get("changes") or []]
        out.append("")
    return "\n".join(out).strip()


# --- the tree a draft gets ----------------------------------------------------------------------------------


def _assets_by_key(model: ConfigModel) -> dict[str, dict[str, Any]]:
    return {key: model.assets_of(kind) for key, kind in COLLECTION_KEYS.items()}


def _node_file(model: ConfigModel, files: Mapping[str, BundleFile], node: str) -> BundleFile | None:
    source = model.nodes[node].source if node in model.nodes else None
    return files.get(source) if source else None


def _edit_node(
    files: dict[str, BundleFile], item: BundleFile, change: Callable[[dict[str, Any]], dict[str, Any]]
) -> None:
    text = item.data.decode("utf-8")
    files[item.path] = BundleFile(
        item.path, replace_settings(text, change(settings_of(text))).encode(), item.mode
    )


def _bundle(files: Iterable[BundleFile]) -> Bundle:
    try:
        return Bundle.of(files)
    except BundleError as exc:
        raise DraftError(422, str(exc)) from exc


def _origin(kind: str, pack_id: str, version: str) -> dict[str, str]:
    """`config_drafts.origin` of a draft a subscription made (TEMPA-082's column)."""
    return {"source": "pack", "kind": kind, "pack": pack_id, "version": version}


# --- the database: subscriptions ----------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def get_subscription(
    session: Session, tenant_id: str, subscription_id: str, *, lock: bool = False
) -> LibrarySubscription:
    try:
        key = uuid.UUID(subscription_id)
    except ValueError:
        raise DraftError(404, "no such subscription") from None
    query = select(LibrarySubscription).where(
        LibrarySubscription.tenant_id == tenant_id, LibrarySubscription.id == key
    )
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise DraftError(404, "no such subscription")
    return row


def _current(session: Session, tenant_id: str) -> list[LibrarySubscription]:
    return list(
        session.scalars(
            select(LibrarySubscription)
            .where(LibrarySubscription.tenant_id == tenant_id, LibrarySubscription.status != "ended")
            .order_by(LibrarySubscription.pack_id)
        )
    )


def _draft(session: Session, draft_id: uuid.UUID | None) -> ConfigDraft | None:
    return session.get(ConfigDraft, draft_id) if draft_id is not None else None


def reconcile(session: Session, tenant_id: str) -> None:
    """Bring the subscriptions' status in line with the live config, which is the truth: a pack that is live
    makes its subscription active at the live version; one that is gone ends it; a subscribing draft that was
    discarded ends a pending subscription, an unsubscribing draft that was discarded keeps it active. A
    proposal whose draft is closed, or whose version is live, is cleared. Commits when something changed."""
    rows = _current(session, tenant_id)
    if not rows:
        return
    live = live_model(session, tenant_id)
    packs = live[1].packs if live is not None else {}
    changed = False
    for row in rows:
        before = (row.status, row.version, row.draft_id, row.proposal_draft_id)
        ref = packs.get(row.pack_id)
        draft = _draft(session, row.draft_id)
        if row.status == "pending":
            if ref is not None:
                row.status, row.version, row.draft_id = "active", ref.version, None
            elif draft is None or draft.status != "open":
                row.status = "ended"
        elif row.status == "active":
            if ref is None:
                row.status = "ended"
            else:
                row.version = ref.version
        elif row.status == "unsubscribing":
            if ref is None:
                row.status, row.draft_id = "ended", None
            elif draft is None or draft.status != "open":
                row.status, row.draft_id, row.version = "active", None, ref.version
        proposal = _draft(session, row.proposal_draft_id)
        if row.proposal_draft_id is not None and (
            proposal is None
            or proposal.status != "open"
            or row.status == "ended"
            or (ref is not None and ref.version == row.proposal_version)
        ):
            row.proposal_draft_id, row.proposal_version = None, None
        if (row.status, row.version, row.draft_id, row.proposal_draft_id) != before:
            row.updated_at = _now()
            changed = True
    if changed:
        session.commit()


@dataclass(frozen=True)
class Subscribed:
    subscription: LibrarySubscription
    draft: ConfigDraft
    changed: list[str]
    """The paths the draft adds or changes against live (for a Git tenant to commit)."""
    removed: list[str]


def _live(session: Session, tenant_id: str) -> tuple[ConfigVersion, ConfigModel, dict[str, BundleFile]]:
    live = live_model(session, tenant_id)
    if live is None:
        raise DraftError(409, "this tenant has no live config yet: publish one first, then subscribe")
    version, model = live
    bundle = drafts.version_bundle(session, version)
    return version, model, {f.path: f for f in bundle.files}


def _changes(
    before: Mapping[str, BundleFile], after: Mapping[str, BundleFile]
) -> tuple[list[str], list[str]]:
    changed = sorted(p for p, f in after.items() if p not in before or before[p].blob != f.blob)
    removed = sorted(p for p in before if p not in after)
    return changed, removed


@dataclass(frozen=True)
class Plan:
    """What subscribing would do, before anything is written: the tree a draft would get and the node's
    settings before and after."""

    pack: LibraryPack
    row: LibraryPackVersion
    base: ConfigVersion
    content: PackContent
    node: str
    node_file: BundleFile
    values: dict[str, dict[str, str]]
    names: dict[str, list[str]]
    defaults: dict[str, Any] | None
    before: dict[str, Any]
    after: dict[str, Any]
    tree: Bundle
    changed: list[str]
    removed: list[str]


def plan(
    session: Session,
    tenant_id: str,
    *,
    node: str,
    pack_id: str,
    version: str = "latest",
    adopt_defaults: bool = False,
    mcp_values: Mapping[str, Mapping[str, str]] | None = None,
) -> Plan:
    """Check a subscription and work out its draft's tree without writing anything (DraftError with the
    reason it is refused). `subscribe` makes the draft from it; `preview_json` shows it (TEMPA-121)."""
    reconcile(session, tenant_id)
    existing = next((s for s in _current(session, tenant_id) if s.pack_id == pack_id), None)
    if existing is not None:
        raise DraftError(
            409,
            f"this tenant subscribes to {pack_id} already (on {existing.node_id}, {existing.status}): one "
            "subscription per pack; unsubscribe first to move it",
            subscription=str(existing.id),
        )
    try:
        pack, row = library.get_version(session, pack_id, version)
    except library.NotFound:
        raise DraftError(404, f"no library pack {pack_id} {version} that your tenant may see") from None
    if row.yanked_at is not None:
        raise DraftError(
            409, f"{pack_id} {row.version} was yanked ({row.yank_reason}): subscribe to another version"
        )
    base, model, live_files = _live(session, tenant_id)
    if node not in model.nodes:
        raise DraftError(404, f"no node {node} in the live config")
    node_file = _node_file(model, live_files, node)
    if node_file is None:
        raise DraftError(409, f"node {node} is not in the config's own files (an overlay node): pick another")
    if pack_id in model.packs:
        raise DraftError(409, f"the live config has {PACKS_DIR}/{pack_id}/ already")
    content = pack_content(session, pack, row)
    values = check_values(content, mcp_values or {})
    names = filled(content, values)
    known = _assets_by_key(model)
    clashes = [
        f"{kind}: {n}" for kind in PACK_KINDS for n in content.contents.get(kind, []) if n in known[kind]
    ]
    if clashes:
        raise DraftError(
            409,
            f"{pack_id} has assets with the names of the config's own ({', '.join(clashes)}): asset names "
            "are one namespace; rename yours first",
            clashes=clashes,
        )
    defaults = content.defaults if adopt_defaults else None
    if defaults:
        mcp_default = defaults.get("mcp") if isinstance(defaults.get("mcp"), dict) else {}
        missing = [n for n in (mcp_default or {}).get("add") or [] if n not in names["mcp"]]
        if missing:
            raise DraftError(
                422,
                f"the pack's default settings use the MCP template(s) {', '.join(missing)}: give their "
                "placeholders in mcp_values",
            )
    files = dict(live_files)
    before = settings_of(node_file.data.decode("utf-8"))
    _edit_node(files, node_file, lambda s: add_assets(s, names, defaults))
    for item in materialise(content, node, values):
        files[item.path] = item
    changed, removed = _changes(live_files, files)
    return Plan(
        pack=pack,
        row=row,
        base=base,
        content=content,
        node=node,
        node_file=node_file,
        values=values,
        names=names,
        defaults=defaults,
        before=before,
        after=settings_of(files[node_file.path].data.decode("utf-8")),
        tree=_bundle(files.values()),
        changed=changed,
        removed=removed,
    )


def preview_json(found: Plan) -> dict[str, Any]:
    """`POST /v1/library/subscriptions/preview`: what subscribing would change, for the subscribe dialog.
    `adopted`: the default settings taken for keys the node does not set; `kept`: default keys the node sets
    already (its own setting stays); `skipped_mcp`: templates left out for want of their values."""
    defaults = found.defaults or {}
    keys = set(found.before) | set(found.after)
    return {
        "pack": found.pack.id,
        "version": found.row.version,
        "node": found.node,
        "node_file": found.node_file.path,
        "settings": {"before": found.before, "after": found.after},
        "adopted": sorted(k for k in defaults if k not in found.before),
        "kept": sorted(k for k in defaults if k in found.before),
        "changed": sorted(k for k in keys if found.before.get(k) != found.after.get(k)),
        "assets": found.names,
        "skipped_mcp": [n for n in found.content.contents.get("mcp", []) if n not in found.names["mcp"]],
        "files": {"changed": found.changed, "removed": found.removed},
    }


def subscribe(
    session: Session,
    tenant_id: str,
    actor: str,
    *,
    node: str,
    pack_id: str,
    version: str = "latest",
    adopt_defaults: bool = False,
    proposals: bool = True,
    mcp_values: Mapping[str, Mapping[str, str]] | None = None,
) -> Subscribed:
    """Subscribe the tenant to a library pack it may see, on `node`: a draft that materialises the pack and
    adds its assets to the node's settings (and, with `adopt_defaults`, the pack's default settings). The
    subscription is `pending` until that draft (or, for a Git tenant, the commit of its files) is live.
    Audited `library.subscribe`."""
    found = plan(
        session,
        tenant_id,
        node=node,
        pack_id=pack_id,
        version=version,
        adopt_defaults=adopt_defaults,
        mcp_values=mcp_values,
    )
    row, pack = found.row, found.pack
    description = (
        f"Subscribes to the library pack {pack_id} {row.version} ({pack.name}) on {node}: its files under "
        f"{PACKS_DIR}/{pack_id}/ and its assets in {found.node_file.path}.\n\n"
        f"{changelog_text(found.content, None)}"
    )
    draft = drafts.create(
        session,
        tenant_id,
        actor,
        f"Subscribe to {pack_id} {row.version} on {node}",
        found.base,
        tree=found.tree,
        origin=_origin("subscribe", pack_id, row.version),
        description=description,
    )
    subscription = LibrarySubscription(
        tenant_id=tenant_id,
        node_id=node,
        pack_id=pack_id,
        version=row.version,
        status="pending",
        proposals=proposals,
        draft_id=draft.id,
        created_by=actor,
    )
    session.add(subscription)
    session.flush()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.LIBRARY_SUBSCRIBE,
        target=f"{pack_id}@{row.version}",
        details={
            "pack": pack_id,
            "version": row.version,
            "node": node,
            "draft": str(draft.id),
            "adopt_defaults": adopt_defaults,
            "proposals": proposals,
        },
    )
    session.commit()
    return Subscribed(subscription, draft, found.changed, found.removed)


def unsubscribe(session: Session, tenant_id: str, actor: str, subscription_id: str) -> Subscribed | None:
    """End a subscription. A pending one ends at once (its subscribing draft is discarded); an active one gets
    a draft that removes `packs/<id>/` and the pack's assets from the node's settings, and is `unsubscribing`
    until that draft is live. Audited `library.unsubscribe`."""
    reconcile(session, tenant_id)
    row = get_subscription(session, tenant_id, subscription_id, lock=True)
    if row.status == "ended":
        raise DraftError(409, "this subscription has ended already")
    if row.status == "unsubscribing":
        raise DraftError(
            409, "a draft that unsubscribes is open already: publish or discard it", draft=str(row.draft_id)
        )
    details: dict[str, Any] = {"pack": row.pack_id, "version": row.version, "node": row.node_id}
    result: Subscribed | None = None
    if row.status == "pending":
        siblings = [
            s.pack_id
            for s in _current(session, tenant_id)
            if s.id != row.id and s.draft_id is not None and s.draft_id == row.draft_id
        ]
        if siblings:
            raise DraftError(
                409,
                f"{row.pack_id} is part of one draft with {', '.join(siblings)} (the initial setup from your "
                "partner): publish it and unsubscribe afterwards, or discard the draft to drop them all",
                draft=str(row.draft_id),
            )
        draft = _draft(session, row.draft_id)
        if draft is not None and draft.status == "open":
            drafts.discard(session, tenant_id, str(draft.id), actor)
        row.status, row.draft_id = "ended", None
    else:
        base, model, live_files = _live(session, tenant_id)
        ref = model.packs.get(row.pack_id)
        files = without_pack(live_files.values(), row.pack_id)
        names = dict(ref.assets) if ref is not None else {}
        node_file = _node_file(model, files, row.node_id)
        if node_file is not None and names:
            _edit_node(files, node_file, lambda s: remove_assets(s, names))
        tree = _bundle(files.values())
        changed, removed = _changes(live_files, files)
        draft = drafts.create(
            session,
            tenant_id,
            actor,
            f"Unsubscribe from {row.pack_id}",
            base,
            tree=tree,
            origin=_origin("unsubscribe", row.pack_id, row.version),
            description=(
                f"Removes the library pack {row.pack_id} {row.version}: {PACKS_DIR}/{row.pack_id}/ and its "
                f"assets in the settings of {row.node_id}. Settings taken over from the pack's defaults stay."
            ),
        )
        row.status, row.draft_id = "unsubscribing", draft.id
        details["draft"] = str(draft.id)
        result = Subscribed(row, draft, changed, removed)
    row.updated_at = _now()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.LIBRARY_UNSUBSCRIBE,
        target=f"{row.pack_id}@{row.version}",
        details=details,
    )
    session.commit()
    return result


# --- the initial setup of a partner's new client (TEMPA-169) ------------------------------------------------

TENANT_NODE = "tenant"
"""In a partner's default packs: the client's tenant node, whatever the client's id."""
INITIAL_HEADER = (
    "# Written by Tempa ({story}): the initial setup of {tenant} with the default packs of {source}.\n"
    "# This is the tenant's own config from now on: change it here, in a draft.\n"
)
INSTALLATION = "the installation"
"""Whose default packs a new tenant gets when no partner manages it (TEMPA-120)."""


@dataclass(frozen=True)
class InitialPack:
    """One of a partner's default packs for a new client."""

    pack: str
    version: str = "latest"
    node: str = TENANT_NODE
    adopt_defaults: bool = False


@dataclass
class InitialSetup:
    draft: ConfigDraft | None
    subscriptions: list[LibrarySubscription]
    skipped: list[dict[str, str]]
    """`{pack, reason}` for each default pack that was left out."""


def initial_files(tenant_id: str, tenant_name: str, partner_name: str | None) -> dict[str, BundleFile]:
    """The smallest config a new tenant can have: its `tenant.yaml` (pure)."""
    story = "TEMPA-169" if partner_name else "TEMPA-120"
    header = INITIAL_HEADER.format(story=story, tenant=tenant_id, source=partner_name or INSTALLATION)
    body = yaml.safe_dump({"id": tenant_id, "name": tenant_name}, sort_keys=False, allow_unicode=True)
    return {"tenant.yaml": BundleFile("tenant.yaml", (header + body).encode())}


def _node_path(files: dict[str, BundleFile], tenant_id: str, node: str) -> str:
    """The file of `node` in an initial tree: `tenant.yaml` for the tenant node; another node is made as a
    team under the tenant node when the tree has none."""
    if node == tenant_id:
        return "tenant.yaml"
    path = f"nodes/{node}/node.yaml"
    if path not in files:
        files[path] = BundleFile(path, yaml.safe_dump({"kind": "team", "id": node}, sort_keys=False).encode())
    return path


def initial_setup(
    session: Session,
    tenant_id: str,
    tenant_name: str,
    actor: str,
    packs: Sequence[InitialPack],
    *,
    partner: Mapping[str, str] | None,
) -> InitialSetup:
    """A brand-new client's first config with its partner's default packs, as one draft (TEMPA-169), or a new
    tenant's with the installation's default packs (`partner` None, TEMPA-120: the free tier's baseline): its
    `tenant.yaml`, every default pack under `packs/<id>/` with its assets in its node's settings, and a
    `pending` subscription per pack. One draft, not one per pack: every draft of an empty tenant adds
    `tenant.yaml`, so a second one could never be published after the first without a conflict.

    `session` is bound to the client. Only for a client without a config and subscriptions; a pack the client
    may not see, a yanked version or a pack whose asset names clash with an earlier one is left out
    (`skipped`).
    MCP templates get no values here (the client fills them later); adopted default settings leave out `mcp`.
    Audited `library.subscribe` per pack. Commits."""
    if live_model(session, tenant_id) is not None or _current(session, tenant_id):
        reason = "the client has a config already: subscribe in the client instead"
        return InitialSetup(None, [], [{"pack": p.pack, "reason": reason} for p in packs])
    files = initial_files(tenant_id, tenant_name, partner["name"] if partner else None)
    known: dict[str, set[str]] = {kind: set() for kind in PACK_KINDS}
    chosen: list[tuple[InitialPack, LibraryPack, LibraryPackVersion, str]] = []
    skipped: list[dict[str, str]] = []
    notes: list[str] = []
    for item in packs:
        try:
            pack, row = library.get_version(session, item.pack, item.version)
        except library.NotFound:
            skipped.append({"pack": item.pack, "reason": f"no version {item.version} the tenant may see"})
            continue
        if row.yanked_at is not None:
            skipped.append({"pack": item.pack, "reason": f"{row.version} was yanked ({row.yank_reason})"})
            continue
        if any(c[1].id == pack.id for c in chosen):
            skipped.append({"pack": item.pack, "reason": "listed twice"})
            continue
        content = pack_content(session, pack, row)
        clashes = [f"{k}: {n}" for k in PACK_KINDS for n in content.contents.get(k, []) if n in known[k]]
        if clashes:
            skipped.append(
                {"pack": item.pack, "reason": f"asset names of another pack ({', '.join(clashes)})"}
            )
            continue
        node = tenant_id if item.node == TENANT_NODE else item.node
        path = _node_path(files, tenant_id, node)
        defaults = dict(content.defaults) if item.adopt_defaults else None
        if defaults and defaults.pop("mcp", None) is not None:
            notes.append(f"{pack.id}: its default MCP settings need template values; add them in the client.")
        text = files[path].data.decode("utf-8")
        settings = add_assets(settings_of(text), filled(content, {}), defaults)
        files[path] = BundleFile(path, replace_settings(text, settings).encode(), files[path].mode)
        for item_file in materialise(content, node, {}):
            files[item_file.path] = item_file
        for kind in PACK_KINDS:
            known[kind] |= set(content.contents.get(kind, []))
        chosen.append((item, pack, row, node))
    if not chosen:
        return InitialSetup(None, [], skipped)
    listed = ", ".join(f"{p.id} {r.version}" for _, p, r, _ in chosen)
    whose = f"its partner {partner['name']}" if partner else INSTALLATION
    lines = [
        f"The initial setup of {tenant_id} with the default packs of {whose}: {listed}.",
        "Each pack is under packs/<id>/ with its assets in the settings of its node. Once published, the "
        "packs are subscriptions like any other: newer versions come in as update proposals, and the tenant "
        "can unsubscribe.",
        *notes,
    ]
    for _, pack, row, node in chosen:
        changes = changelog_text(pack_content(session, pack, row), None)
        lines += ["", f"# {pack.id} {row.version} on {node}", changes]
    chosen_packs = [{"pack": p.id, "version": r.version} for _, p, r, _ in chosen]
    origin: dict[str, Any] = (
        {"source": "partner", "kind": "initial", "partner": partner["id"], "packs": chosen_packs}
        if partner
        else {"source": "installation", "kind": "initial", "packs": chosen_packs}
    )
    draft = drafts.create(
        session,
        tenant_id,
        actor,
        f"Initial setup from {partner['name']}: {listed}" if partner else f"Initial setup: {listed}",
        None,
        tree=_bundle(files.values()),
        origin=origin,
        description="\n".join(lines).strip(),
    )
    rows: list[LibrarySubscription] = []
    for item, pack, row, node in chosen:
        subscription = LibrarySubscription(
            tenant_id=tenant_id,
            node_id=node,
            pack_id=pack.id,
            version=row.version,
            status="pending",
            proposals=True,
            draft_id=draft.id,
            created_by=actor,
        )
        session.add(subscription)
        rows.append(subscription)
        audit.record(
            session,
            tenant_id=tenant_id,
            actor=actor,
            action=audit.Action.LIBRARY_SUBSCRIBE,
            target=f"{pack.id}@{row.version}",
            details={
                "pack": pack.id,
                "version": row.version,
                "node": node,
                "draft": str(draft.id),
                "adopt_defaults": item.adopt_defaults,
                "proposals": True,
                "initial_setup": True,
                "partner": partner["id"] if partner else None,
            },
        )
    session.commit()
    return InitialSetup(draft, rows, skipped)


def set_proposals(
    session: Session, tenant_id: str, subscription_id: str, proposals: bool, actor: str
) -> LibrarySubscription:
    """Switch update proposals on or off; audited `library.proposals` when it changes."""
    row = get_subscription(session, tenant_id, subscription_id, lock=True)
    if row.status == "ended":
        raise DraftError(409, "this subscription has ended")
    if row.proposals != proposals:
        row.proposals, row.updated_at = proposals, _now()
        audit.record(
            session,
            tenant_id=tenant_id,
            actor=actor,
            action=audit.Action.LIBRARY_PROPOSALS,
            target=str(row.id),
            details={"pack": row.pack_id, "node": row.node_id, "proposals": proposals},
        )
    session.commit()
    return row


# --- update proposals ---------------------------------------------------------------------------------------


@dataclass
class Proposal:
    subscription: str
    pack: str
    outcome: str
    """proposed, up_to_date, open_proposal, not_visible, no_installable_version, pinned_ahead, not_live."""
    version: str | None = None
    draft: str | None = None

    def json(self) -> dict[str, Any]:
        return {
            "subscription": self.subscription,
            "pack": self.pack,
            "outcome": self.outcome,
            "version": self.version,
            "draft": self.draft,
        }


def _latest(versions: Sequence[LibraryPackVersion]) -> LibraryPackVersion | None:
    return next((v for v in versions if v.yanked_at is None), None)


def _propose_one(
    session: Session, tenant_id: str, actor: str, row: LibrarySubscription, version: str | None = None
) -> Proposal:
    outcome = Proposal(str(row.id), row.pack_id, "up_to_date")
    open_draft = _draft(session, row.proposal_draft_id)
    if open_draft is not None and open_draft.status == "open":
        outcome.outcome, outcome.version, outcome.draft = (
            "open_proposal",
            row.proposal_version,
            str(open_draft.id),
        )
        return outcome
    try:
        pack, versions = library.get_pack(session, row.pack_id)
    except library.NotFound:
        outcome.outcome = "not_visible"
        return outcome
    latest = (
        _latest(versions)
        if version is None
        else next((v for v in versions if v.version == version and v.yanked_at is None), None)
    )
    if latest is None:
        outcome.outcome = "no_installable_version"
        return outcome
    if semver_key(latest.version) <= semver_key(row.version):
        outcome.outcome = "up_to_date" if latest.version == row.version else "pinned_ahead"
        return outcome
    base, model, live_files = _live(session, tenant_id)
    ref = model.packs.get(row.pack_id)
    if ref is None:
        outcome.outcome = "not_live"
        return outcome
    old_lock = lock_of(live_files, row.pack_id)
    content = pack_content(session, pack, latest)
    values = {
        k: dict(v)
        for k, v in (old_lock.get("mcp_values") or {}).items()
        if k in content.placeholders and set(v) <= set(content.placeholders[k])
    }
    names = filled(content, values)
    added = {k: [n for n in names[k] if n not in ref.assets.get(k, [])] for k in PACK_KINDS}
    gone = {k: [n for n in ref.assets.get(k, []) if n not in names[k]] for k in PACK_KINDS}
    files = without_pack(live_files.values(), row.pack_id)
    node_file = _node_file(model, files, row.node_id)
    if node_file is not None:
        _edit_node(files, node_file, lambda s: remove_assets(add_assets(s, added), gone))
    for item in materialise(content, row.node_id, values):
        files[item.path] = item
    tree = _bundle(files.values())
    notes: list[str] = []
    for label, change in (("Adds", added), ("Removes", gone)):
        listed = [f"{k} {', '.join(v)}" for k, v in change.items() if v]
        if listed:
            notes.append(f"{label} on {row.node_id}: {'; '.join(listed)}.")
    unfilled = [n for n in content.contents.get("mcp", []) if n not in names["mcp"]]
    if unfilled:
        notes.append(f"MCP template(s) without values, not added: {', '.join(unfilled)}.")
    description = "\n".join(
        [
            f"Updates the library pack {row.pack_id} from {row.version} to {latest.version} "
            f"({pack.name}). Proposed by Tempa; nothing changes until this draft is published.",
            *notes,
            "",
            changelog_text(content, row.version),
        ]
    ).strip()
    draft = drafts.create(
        session,
        tenant_id,
        actor,
        f"Update {row.pack_id} to {latest.version}",
        base,
        tree=tree,
        origin=_origin("update", row.pack_id, latest.version),
        description=description,
    )
    row.proposal_draft_id, row.proposal_version, row.updated_at = draft.id, latest.version, _now()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.LIBRARY_PROPOSE,
        target=f"{row.pack_id}@{latest.version}",
        channel="library" if actor == PROPOSER else None,
        details={"pack": row.pack_id, "from": row.version, "to": latest.version, "draft": str(draft.id)},
    )
    session.commit()
    outcome.outcome, outcome.version, outcome.draft = "proposed", latest.version, str(draft.id)
    return outcome


def propose(session: Session, tenant_id: str, actor: str, *, pack_id: str | None = None) -> list[Proposal]:
    """For each active subscription that wants proposals (of `pack_id`, or all): when a newer installable
    version is out than the pinned one, one open draft "Update <pack> to <version>" with the changelog. Never
    a second while one is open, never a yanked version, never a downgrade, never a publish. Each
    subscription's row is locked while it is looked at, so two runs make one proposal."""
    reconcile(session, tenant_id)
    ids = [
        r.id
        for r in _current(session, tenant_id)
        if r.status == "active" and r.proposals and (pack_id is None or r.pack_id == pack_id)
    ]
    out: list[Proposal] = []
    for key in ids:
        row = get_subscription(session, tenant_id, str(key), lock=True)
        try:
            out.append(_propose_one(session, tenant_id, actor, row))
        except DraftError as exc:
            session.rollback()
            log.warning(
                "update proposal for %s of tenant %s refused: %s", row.pack_id, tenant_id, exc.message
            )
            out.append(Proposal(str(key), row.pack_id, f"refused: {exc.message}"))
        session.commit()  # the row lock
    return out


def propose_version(
    session: Session, tenant_id: str, actor: str, pack_id: str, version: str | None = None
) -> Proposal | None:
    """A partner's proposal to one of its clients (TEMPA-281): `version` of `pack_id` (default the newest
    installable one) as an update proposal for the tenant's subscription to it, like the periodic job's, by
    the partner admin. None when the tenant does not subscribe to the pack. No draft for a subscription that
    is not active (`pending`, `unsubscribing`), one whose admins turned proposals off (`proposals_off`), one
    with an open proposal, or one already at or past the version. Never a publish."""
    reconcile(session, tenant_id)
    found = next((r for r in _current(session, tenant_id) if r.pack_id == pack_id), None)
    if found is None:
        return None
    if found.status != "active":
        return Proposal(str(found.id), pack_id, found.status)
    if not found.proposals:
        return Proposal(str(found.id), pack_id, "proposals_off")
    row = get_subscription(session, tenant_id, str(found.id), lock=True)
    try:
        made = _propose_one(session, tenant_id, actor, row, version)
    except DraftError as exc:
        session.rollback()
        log.warning("update proposal for %s of tenant %s refused: %s", pack_id, tenant_id, exc.message)
        made = Proposal(str(found.id), pack_id, f"refused: {exc.message}")
    session.commit()  # the row lock
    return made


def tenants_to_propose(session: Session, pack_id: str | None) -> list[str]:
    """Active tenants with a current subscription that wants proposals (of `pack_id`, or of any pack).
    Reviewed system context: tenant ids only, to run the proposals per tenant in a session bound to it."""
    with system_context(session, "library: tenants with pack subscriptions"):
        query = (
            select(LibrarySubscription.tenant_id)
            .join(Tenant, Tenant.id == LibrarySubscription.tenant_id)
            .where(
                LibrarySubscription.status != "ended",  # `propose` reconciles with the live config first
                LibrarySubscription.proposals.is_(True),
                Tenant.status == "active",
            )
            .distinct()
        )
        if pack_id is not None:
            query = query.where(LibrarySubscription.pack_id == pack_id)
        return sorted(session.scalars(query))


def propose_everywhere(settings: Settings, pack_id: str | None = None) -> dict[str, int]:
    """Update proposals for every tenant (the periodic job, and after a new pack version is published), each
    in a session bound to that tenant, so it sees only the packs that tenant may see."""
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    with factory() as session:
        tenants = tenants_to_propose(session, pack_id)
        session.commit()
    outcome = {"tenants": len(tenants), "proposed": 0, "failed": 0}
    for tenant in tenants:
        with factory() as session:
            bind_tenant(session, tenant)
            try:
                made = propose(session, tenant, PROPOSER, pack_id=pack_id)
            except Exception:
                log.exception("library update proposals for tenant %s failed", tenant)
                session.rollback()
                outcome["failed"] += 1
                continue
        outcome["proposed"] += sum(1 for p in made if p.outcome == "proposed")
    return outcome


async def proposal_loop(settings: Settings, first_delay: float = 600.0) -> None:
    """Every `library_proposal_hours`, propose updates for every tenant's subscriptions."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            outcome = await asyncio.to_thread(propose_everywhere, settings)
            if outcome["proposed"] or outcome["failed"]:
                log.info("library update proposals: %s", outcome)
        except Exception:
            log.exception("library update proposals failed")
        await asyncio.sleep(max(60.0, settings.library_proposal_hours * 3600.0))


# --- JSON ---------------------------------------------------------------------------------------------------


def _draft_ref(draft: ConfigDraft | None) -> dict[str, Any] | None:
    if draft is None:
        return None
    return {"id": str(draft.id), "title": draft.title, "status": draft.status}


def subscription_json(
    session: Session, row: LibrarySubscription, partner: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """A subscription with what the library says about it now: the newest installable version the tenant may
    see, whether an update is out, and a warning when the pinned version was yanked or the pack is gone.
    `partner` (the tenant's partner, `{id, name}`): `from_partner` labels the partner's packs (TEMPA-169)."""
    body: dict[str, Any] = {
        "id": str(row.id),
        "pack": row.pack_id,
        "node": row.node_id,
        "version": row.version,
        "status": row.status,
        "proposals": row.proposals,
        "draft": _draft_ref(_draft(session, row.draft_id)),
        "proposal": (
            {"version": row.proposal_version, "draft": _draft_ref(_draft(session, row.proposal_draft_id))}
            if row.proposal_draft_id is not None
            else None
        ),
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "name": None,
        "publisher": None,
        "from_partner": None,
        "latest": None,
        "update_available": False,
        "yanked": None,
        "warning": None,
    }
    try:
        pack, versions = library.get_pack(session, row.pack_id)
    except library.NotFound:
        if row.status != "ended":
            body["warning"] = "the pack is no longer in the library for this tenant: no updates will come"
        return body
    latest = _latest(versions)
    pinned = next((v for v in versions if v.version == row.version), None)
    body |= {
        "name": pack.name,
        "publisher": library.publisher_of(pack),
        "from_partner": library.from_partner(pack, partner),
        "latest": latest.version if latest else None,
        "update_available": latest is not None and semver_key(latest.version) > semver_key(row.version),
    }
    if pinned is not None and pinned.yanked_at is not None and row.status != "ended":
        body["yanked"] = {"at": pinned.yanked_at.isoformat(), "reason": pinned.yank_reason}
        newer = f": update to {latest.version}" if body["update_available"] and latest else ""
        body["warning"] = f"{row.pack_id} {row.version} was yanked ({pinned.yank_reason}){newer}"
    return body


def listing(session: Session, tenant_id: str, *, include_ended: bool = False) -> dict[str, Any]:
    reconcile(session, tenant_id)
    query = select(LibrarySubscription).where(LibrarySubscription.tenant_id == tenant_id)
    if not include_ended:
        query = query.where(LibrarySubscription.status != "ended")
    rows = session.scalars(query.order_by(LibrarySubscription.pack_id, LibrarySubscription.created_at)).all()
    live = live_model(session, tenant_id)
    tracked = {r.pack_id for r in rows if r.status != "ended"}
    untracked = sorted(p for p in (live[1].packs if live else {}) if p not in tracked)
    partner = tenant_list.partner_label(session, tenant_id)
    return {
        "subscriptions": [subscription_json(session, r, partner) for r in rows],
        "untracked": untracked,
        "partner": partner,
    }


def git_instructions(
    session: Session, settings: Settings, tenant_id: str, result: Subscribed
) -> dict[str, Any] | None:
    """For a Git tenant: the draft cannot be published here; commit its files instead."""
    effective = tenant_settings.load(session, settings, tenant_id)
    refusal = drafts.git_refusal(effective)
    if refusal is None:
        return None
    return {
        "message": (
            "This tenant's config comes from Git: commit the draft's changes to the config repo (the "
            "subscription becomes active once that commit is live). Download the draft's tree as a zip, or "
            "copy the changed files; delete the removed ones."
        ),
        "refusal": refusal,
        "archive": f"/v1/config/drafts/{result.draft.id}/archive",
        "changed": result.changed,
        "removed": result.removed,
    }
