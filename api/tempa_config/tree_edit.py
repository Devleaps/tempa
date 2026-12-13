"""Structured edits of a config tree (TEMPA-085): nodes, repos, group bindings and settings as operations.

tempa-web's tree editor and the MCP tools change a draft with operations instead of YAML. Each operation is
applied to the draft's files (a path → bytes mapping) and writes the node's `node.yaml` (or `tenant.yaml`)
again; the draft then runs the validator on the new tree as for any file change, so the validator stays the
one judge of a config. The operations themselves refuse what can never be right or would lose work: a kind
under a kind it must sit above, a repo another node has, deleting a node that still has children or repos
(unless forced), a value of the wrong shape.

**YAML.** The files are written with PyYAML in a fixed form, so the same tree always gives the same bytes:
top-level keys in a fixed order (unknown keys after them), settings in the catalogue's order, group bindings
and short settings as flow mappings. A file an operation writes loses its comments; every other file stays
byte for byte. Pure: no I/O.
"""

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tempa_config.catalogue import CATALOGUE
from tempa_config.model import (
    KIND_RANK,
    NODE_ID,
    PACK_LOCK,
    PACKS_DIR,
    GroupBinding,
    Mode,
    parse_settings,
)
from tempa_config.repos import REPO, canonical, repo_key
from tempa_config.yaml_lines import safe_load

TENANT_FILE = "tenant.yaml"
NODES = "nodes"
KIND_ORDER = "tenant → opco → dept → team → project"
MAX_NAME = 200
MAX_OPERATIONS = 50


class EditError(Exception):
    """An operation that cannot be done: the HTTP status for the answer, why, and optionally the next
    `action` for the caller (`subscription`: a library pack's file, changed only through the pack)."""

    def __init__(self, status: int, message: str, action: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.action = action


# --- operations -------------------------------------------------------------------------------------------


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AddNode(_Op):
    """A new node under `parent` (a node id; the tenant's id for an opco), in `<parent's folder>/<id>/`."""

    op: Literal["add_node"]
    id: str = Field(pattern=NODE_ID, max_length=64)
    kind: Literal["opco", "dept", "team", "project"]
    parent: str
    name: str | None = Field(default=None, max_length=MAX_NAME)


class UpdateNode(_Op):
    """Change a node's name, repos (the whole list) or group bindings (the whole list); None leaves it.

    A node's id never changes: roles granted in Tempa and the tenant's default_node refer to it."""

    op: Literal["update_node"]
    node: str
    name: str | None = Field(default=None, max_length=MAX_NAME)
    repos: list[str] | None = None
    groups: list[GroupBinding] | None = None


class MoveNode(_Op):
    """Move a node (its folder, with its subtree) under another parent."""

    op: Literal["move_node"]
    node: str
    parent: str


class DeleteNode(_Op):
    """Delete a node's folder. Refused while it has child nodes or repos, unless `force` (then its whole
    subtree goes)."""

    op: Literal["delete_node"]
    node: str
    force: bool = False


class SetSetting(_Op):
    """Set one setting on a node, replacing what that node had for it, with the fields its shape takes (see
    the settings catalogue): `list` add/remove, `object` allow/ask/deny, `value` value. `unset` removes it
    from the node, so the levels above apply."""

    op: Literal["set_setting"]
    node: str
    key: str
    mode: Mode | None = None
    value: Any = None
    add: list[str | dict[str, Any]] | None = None
    """Asset names (`list`), or exception entries (`entries`: policy_exceptions)."""
    remove: list[str] | None = None
    allow: list[str] | None = None
    ask: list[str] | None = None
    deny: list[str] | None = None
    unset: bool = False


Operation = Annotated[AddNode | UpdateNode | MoveNode | DeleteNode | SetSetting, Field(discriminator="op")]


# --- reading the tree from the files ----------------------------------------------------------------------


@dataclass
class Entry:
    """A node as its file says, before validation."""

    id: str
    kind: str
    name: str
    parent: str | None
    file: str
    data: dict[str, Any]

    @property
    def folder(self) -> str:
        """Where its children's folders go: `nodes/` for the tenant, else its own folder."""
        return NODES if self.file == TENANT_FILE else posixpath.dirname(self.file)


@dataclass
class Tree:
    nodes: dict[str, Entry] = field(default_factory=dict)
    """By id, the tenant first, then depth-first."""
    broken: list[tuple[str, str]] = field(default_factory=list)
    """(file, why) of node files that do not load."""
    duplicates: set[str] = field(default_factory=set)

    @property
    def tenant(self) -> Entry:
        return next(iter(self.nodes.values()))

    def get(self, node_id: str) -> Entry:
        if node_id in self.duplicates:
            raise EditError(
                409, f"node id '{node_id}' is used by more than one file: fix that in the files first"
            )
        entry = self.nodes.get(node_id)
        if entry is None:
            raise EditError(404, f"no node '{node_id}' in this draft")
        return entry

    def children(self, node_id: str) -> list[Entry]:
        return [n for n in self.nodes.values() if n.parent == node_id]

    def path(self, node_id: str) -> list[str]:
        chain = [node_id]
        while (parent := self.nodes[chain[-1]].parent) is not None:
            chain.append(parent)
        return chain[::-1]


def _load(path: str, data: bytes) -> dict[str, Any]:
    try:
        loaded = safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"not valid YAML ({str(exc).splitlines()[0]})") from exc
    if not isinstance(loaded, dict):
        raise ValueError("not a YAML mapping")
    return loaded


def is_node_file(path: str) -> bool:
    parts = path.split("/")
    return len(parts) >= 3 and parts[0] == NODES and parts[-1] == "node.yaml"


def read_tree(files: Mapping[str, bytes]) -> Tree:
    """The nodes the files define, the way the loader finds them: a folder under `nodes/` with a node.yaml
    is a node, a folder without one only groups its children."""
    if TENANT_FILE not in files:
        raise EditError(409, "the draft has no tenant.yaml")
    try:
        tenant_data = _load(TENANT_FILE, files[TENANT_FILE])
    except ValueError as exc:
        raise EditError(409, f"tenant.yaml is {exc}: fix it in the file editor first") from exc
    tenant_id = tenant_data.get("id")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise EditError(409, "tenant.yaml has no id: fix it in the file editor first")
    tree = Tree()
    tree.nodes[tenant_id] = Entry(
        tenant_id, "tenant", str(tenant_data.get("name") or tenant_id), None, TENANT_FILE, tenant_data
    )
    by_folder: dict[str, str | None] = {NODES: tenant_id}
    # Depth-first like the loader: folders compared per segment, so a folder comes before its subfolders.
    for path in sorted((p for p in files if is_node_file(p)), key=lambda p: posixpath.dirname(p).split("/")):
        folder = posixpath.dirname(path)
        parent_folder = posixpath.dirname(folder)
        while parent_folder not in by_folder:
            parent_folder = posixpath.dirname(parent_folder)
        parent = by_folder[parent_folder]
        by_folder[folder] = None  # a node that does not load hides its subtree, as in the loader
        if parent is None:
            tree.broken.append((path, "it sits under a node file that does not load"))
            continue
        try:
            data = _load(path, files[path])
        except ValueError as exc:
            tree.broken.append((path, str(exc)))
            continue
        node_id, kind = data.get("id"), data.get("kind")
        if not isinstance(node_id, str) or kind not in KIND_RANK or kind == "tenant":
            tree.broken.append((path, "it needs an id and a kind (opco, dept, team or project)"))
            continue
        if node_id in tree.nodes:
            tree.duplicates.add(node_id)
            tree.broken.append((path, f"node id '{node_id}' is already used by {tree.nodes[node_id].file}"))
            continue
        by_folder[folder] = node_id
        tree.nodes[node_id] = Entry(node_id, kind, str(data.get("name") or node_id), parent, path, data)
    return tree


# --- writing YAML -----------------------------------------------------------------------------------------

NODE_KEYS = ("kind", "id", "name", "repos", "groups", "settings")
TENANT_KEYS = ("id", "name", "default_node", "profile_ttl", "retention_days", "groups", "settings")
SETTING_FIELDS = ("mode", "add", "bundles", "remove", "allow", "ask", "deny", "value")
GROUP_FIELDS = ("id", "role", "default")
FLOW_WIDTH = 100
"""A setting is one flow mapping when it fits on a line this long (with its key), else a block."""


class _Flow(dict[str, Any]):
    """A mapping written on one line: `{ id: grp, role: developer }`."""


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        # Sequences under a key are indented (`repos:\n  - a`), as in the docs and the hand-written files.
        super().increase_indent(flow, False)


def _represent_flow(dumper: yaml.SafeDumper, data: _Flow) -> yaml.Node:
    return dumper.represent_mapping("tag:yaml.org,2002:map", data, flow_style=True)


_Dumper.add_representer(_Flow, _represent_flow)


def _dump(data: Any) -> str:
    return yaml.dump(
        data, Dumper=_Dumper, sort_keys=False, default_flow_style=False, allow_unicode=True, width=4096
    )


def _ordered(data: Mapping[str, Any], order: Iterable[str]) -> dict[str, Any]:
    keys = list(order)
    out = {k: data[k] for k in keys if k in data}
    out.update({k: v for k, v in data.items() if k not in keys})
    return out


def _setting(key: str, value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    ordered = _ordered(value, SETTING_FIELDS)
    line = _dump({key: _Flow(ordered)})
    return _Flow(ordered) if line.count("\n") == 1 and len(line) <= FLOW_WIDTH - 2 else ordered


def dump_file(data: Mapping[str, Any], *, tenant: bool) -> str:
    """A node.yaml (or tenant.yaml) in the fixed form."""
    out = _ordered(data, TENANT_KEYS if tenant else NODE_KEYS)
    groups = out.get("groups")
    if isinstance(groups, list):
        out["groups"] = [_Flow(_ordered(g, GROUP_FIELDS)) if isinstance(g, dict) else g for g in groups]
    settings = out.get("settings")
    if isinstance(settings, dict):
        ordered = _ordered(settings, CATALOGUE)
        out["settings"] = {k: _setting(k, v) for k, v in ordered.items()}
    return _dump(out)


# --- the operations ---------------------------------------------------------------------------------------

_SCP = re.compile(r"^(?:[\w.-]+@)?(?P<host>[\w.-]+):(?P<path>[^/].*)$")
_URL = re.compile(r"^(?:https?|ssh|git)://(?:[^@/]+@)?(?P<host>[^/:]+)(?::\d+)?/(?P<path>.+)$")


def normalise_repo(value: str) -> str:
    """`git@github.com:Org/Repo.git`, `https://github.com/Org/Repo`, `github.com/Org/Repo/` →
    `github.com/Org/Repo`: the host lowercased, `.git` and slashes trimmed (the resolver ignores case). Azure
    DevOps remotes become `dev.azure.com/org/project/_git/repo` (`tempa_config.repos.canonical`)."""
    text = value.strip()
    match = _URL.match(text) or _SCP.match(text)
    host, path = (match["host"], match["path"]) if match else text.partition("/")[::2]
    repo = canonical(host, path)
    if not re.fullmatch(REPO, repo):
        raise EditError(
            422,
            f"'{value}' is not a repo like github.com/org/name or dev.azure.com/org/project/_git/name, "
            "or a git remote URL of one",
        )
    return repo


def _repo_key(repo: str) -> str:
    return repo_key(repo)


def _kind_check(kind: str, parent: Entry) -> None:
    if KIND_RANK[kind] <= KIND_RANK[parent.kind]:
        raise EditError(
            422, f"a {kind} cannot sit under a {parent.kind} ({parent.id}): kinds go {KIND_ORDER}, top down"
        )


def _occupied(files: Mapping[str, bytes], folder: str) -> bool:
    return any(p.startswith(folder + "/") for p in files)


def write_node(files: dict[str, bytes], entry: Entry) -> None:
    """Write a node's file (its `node.yaml`, or `tenant.yaml`) from its data, in the fixed form."""
    files[entry.file] = dump_file(entry.data, tenant=entry.file == TENANT_FILE).encode()


def _add(files: dict[str, bytes], tree: Tree, op: AddNode) -> str:
    if op.id in tree.nodes or op.id in tree.duplicates:
        owner = tree.nodes[op.id].file if op.id in tree.nodes else "another file"
        raise EditError(409, f"node id '{op.id}' is already used by {owner}")
    parent = tree.get(op.parent)
    _kind_check(op.kind, parent)
    folder = f"{parent.folder}/{op.id}"
    if _occupied(files, folder):
        raise EditError(409, f"{folder}/ exists already in this draft")
    name = (op.name or "").strip() or op.id
    path = f"{folder}/node.yaml"
    files[path] = dump_file({"kind": op.kind, "id": op.id, "name": name}, tenant=False).encode()
    return f"added {op.kind} {op.id} under {parent.id} ({path})"


def _groups(bindings: list[GroupBinding]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for binding in bindings:
        key = (binding.id, binding.role)
        if key in seen:
            raise EditError(422, f"group {binding.id} is bound to {binding.role} twice")
        seen.add(key)
        item: dict[str, Any] = {"id": binding.id.strip(), "role": binding.role}
        if binding.default:
            item["default"] = True
        out.append(item)
    return out


def _update(files: dict[str, bytes], tree: Tree, op: UpdateNode) -> str:
    entry = tree.get(op.node)
    changed: list[str] = []
    if op.name is not None:
        name = op.name.strip()
        if not name:
            raise EditError(422, "a node's name cannot be empty")
        entry.data["name"] = name
        changed.append("name")
    if op.repos is not None:
        if entry.kind == "tenant":
            raise EditError(422, "the tenant has no repos of its own: put them on a node below it")
        repos: list[str] = []
        for value in op.repos:
            repo = normalise_repo(value)
            if _repo_key(repo) not in {_repo_key(r) for r in repos}:
                repos.append(repo)
        owners = {
            _repo_key(str(r)): other.id
            for other in tree.nodes.values()
            if other.id != entry.id and isinstance(other.data.get("repos"), list)
            for r in other.data["repos"]
        }
        for repo in repos:
            if _repo_key(repo) in owners:
                raise EditError(
                    409,
                    f"repo {repo} already belongs to node '{owners[_repo_key(repo)]}': a repo has one node",
                )
        _set_or_drop(entry.data, "repos", repos)
        changed.append("repos")
    if op.groups is not None:
        _set_or_drop(entry.data, "groups", _groups(op.groups))
        changed.append("groups")
    if not changed:
        raise EditError(422, "update_node needs name, repos or groups")
    write_node(files, entry)
    return f"changed {', '.join(changed)} of {entry.id}"


def _set_or_drop(data: dict[str, Any], key: str, value: list[Any] | dict[str, Any]) -> None:
    if value:
        data[key] = value
    else:
        data.pop(key, None)


def _move(files: dict[str, bytes], tree: Tree, op: MoveNode, moved: dict[str, str]) -> str:
    entry = tree.get(op.node)
    if entry.kind == "tenant":
        raise EditError(422, "the tenant is the top of the tree: it cannot move")
    parent = tree.get(op.parent)
    if entry.id in tree.path(parent.id):
        raise EditError(422, f"{entry.id} cannot move under itself or a node below it")
    _kind_check(entry.kind, parent)
    if entry.parent == parent.id:
        return f"{entry.id} is under {parent.id} already"
    old = posixpath.dirname(entry.file)
    new = f"{parent.folder}/{posixpath.basename(old)}"
    if _occupied(files, new):
        raise EditError(409, f"{new}/ exists already in this draft")
    for path in [p for p in files if p.startswith(old + "/")]:
        target = new + path[len(old) :]
        files[target] = files.pop(path)
        moved[target] = moved.pop(path, path)
    return f"moved {entry.id} under {parent.id} ({new}/)"


def subscribed_nodes(files: Mapping[str, bytes]) -> dict[str, str]:
    """Library pack → the node its subscription adds its assets to (`packs/<id>/pack.lock`, TEMPA-118)."""
    out: dict[str, str] = {}
    for path, data in files.items():
        if re.fullmatch(rf"{PACKS_DIR}/[^/]+/{re.escape(PACK_LOCK)}", path):
            try:
                lock = _load(path, data)
            except ValueError:
                continue
            if isinstance(lock.get("node"), str):
                out[str(lock.get("pack") or path.split("/")[1])] = lock["node"]
    return out


def _delete(files: dict[str, bytes], tree: Tree, op: DeleteNode) -> str:
    entry = tree.get(op.node)
    if entry.kind == "tenant":
        raise EditError(422, "the tenant cannot be deleted")
    children = tree.children(entry.id)
    repos = entry.data.get("repos") or []
    if (children or repos) and not op.force:
        raise EditError(
            409,
            f"{entry.id} has {len(children)} child node(s) and {len(repos)} repo(s): move or delete those "
            "first, or delete it with force (its whole subtree goes)",
        )
    folder = posixpath.dirname(entry.file)
    gone = {n.id for n in tree.nodes.values() if n.file.startswith(folder + "/")}
    default = tree.tenant.data.get("default_node")
    if default in gone:
        raise EditError(409, f"{default} is the tenant's default_node: choose another default first")
    for pack, node in subscribed_nodes(files).items():
        if node in gone:
            raise EditError(
                409, f"library pack {pack} is subscribed on {node}: unsubscribe it (or move the node) first"
            )
    for path in [p for p in files if p.startswith(folder + "/")]:
        del files[path]
    return f"deleted {entry.id}" + (f" and {len(gone) - 1} node(s) below it" if len(gone) > 1 else "")


SHAPE_FIELDS = {
    "list": ("add", "remove"),
    "object": ("allow", "ask", "deny"),
    "entries": ("add",),
    "value": ("value",),
}


def setting_body(op: SetSetting) -> dict[str, Any]:
    """The `settings.<key>` mapping the operation writes; 422 when it does not fit the setting's shape."""
    spec = CATALOGUE.get(op.key)
    if spec is None:
        raise EditError(422, f"unknown setting '{op.key}' (known: {', '.join(CATALOGUE)})")
    allowed = SHAPE_FIELDS[spec.shape]
    given = [f for f in ("value", "add", "remove", "allow", "ask", "deny") if getattr(op, f) is not None]
    wrong = [f for f in given if f not in allowed]
    if wrong:
        raise EditError(
            422,
            f"{op.key} is a {spec.shape} setting: it takes {' and '.join(allowed)}, not {', '.join(wrong)}",
        )
    mode = op.mode or spec.default_mode
    if mode not in spec.modes:
        raise EditError(422, f"{op.key} takes mode {' or '.join(spec.modes)}, not {mode}")
    body: dict[str, Any] = {"mode": mode}
    if spec.shape == "value":
        if op.value is None:
            raise EditError(422, f"{op.key} needs a value")
        body["value"] = op.value
    elif spec.shape == "entries":
        if op.add:
            body["add"] = list(op.add)
    else:
        for name in allowed:
            items = getattr(op, name)
            if any(not isinstance(i, str) for i in items or []):
                raise EditError(422, f"{op.key}.{name} takes names, one string per item")
            if items:
                body[name] = list(dict.fromkeys(i.strip() for i in items if isinstance(i, str)))
    try:
        parse_settings({op.key: body})
    except ValidationError as exc:
        raise EditError(422, f"settings.{op.key}: {exc.errors()[0]['msg']}") from exc
    except ValueError as exc:
        raise EditError(422, f"settings.{op.key}: {exc}") from exc
    return body


def _set_setting(files: dict[str, bytes], tree: Tree, op: SetSetting) -> str:
    entry = tree.get(op.node)
    settings = entry.data.get("settings")
    if settings is None:
        settings = {}
    if not isinstance(settings, dict):
        raise EditError(409, f"settings in {entry.file} is not a mapping: fix it in the file editor first")
    if op.unset:
        if op.key not in settings:
            return f"{entry.id} does not set {op.key}"
        del settings[op.key]
        result = f"removed {op.key} from {entry.id}"
    else:
        settings[op.key] = setting_body(op)
        result = f"set {op.key} on {entry.id} ({settings[op.key]['mode']})"
    _set_or_drop(entry.data, "settings", settings)
    write_node(files, entry)
    return result


AnyOperation = AddNode | UpdateNode | MoveNode | DeleteNode | SetSetting


def node_json(tree: Tree, entry: Entry) -> dict[str, Any]:
    """A node as the tree editor shows it: what its file sets (settings as written, not resolved)."""
    data = entry.data
    raw = data.get("settings")
    settings: dict[str, Any] = {}
    for key, value in raw.items() if isinstance(raw, dict) else []:
        if key == "policies" and isinstance(value, dict) and "bundles" in value:
            # `bundles:` is the same as `add:` (docs/config.md); the editor shows one list.
            value = {k: v for k, v in value.items() if k != "bundles"} | {
                "add": [*(value.get("add") or []), *(value.get("bundles") or [])]
            }
        settings[str(key)] = value
    return {
        "id": entry.id,
        "kind": entry.kind,
        "name": entry.name,
        "parent": entry.parent,
        "path": tree.path(entry.id),
        "file": entry.file,
        "repos": [str(r) for r in data.get("repos") or [] if isinstance(r, str)],
        "groups": [g for g in data.get("groups") or [] if isinstance(g, dict)],
        "settings": settings,
        "children": [c.id for c in tree.children(entry.id)],
    }


def asset_names(files: Iterable[str]) -> dict[str, list[str]]:
    """The asset names per kind the files define, by their paths alone (for a tree that does not validate):
    what a list setting's items can name."""
    patterns = {
        "standard": r"standards/([^/]+)\.md",
        "skill": r"skills/([^/]+)/SKILL\.md",
        "command": r"commands/([^/]+)\.md",
        "agent": r"agents/([^/]+)\.md",
        "mcp": r"mcp/([^/]+)\.yaml",
        "bundle": r"policies/([^/]+)/.+\.rego",
    }
    names: dict[str, set[str]] = {kind: set() for kind in patterns}
    for path in files:
        for kind, pattern in patterns.items():
            # The config's own assets, and those of the library packs it subscribed to (TEMPA-118).
            if match := re.fullmatch(rf"(?:{PACKS_DIR}/[^/]+/)?{pattern}", path):
                names[kind].add(match.group(1))
    return {kind: sorted(found) for kind, found in names.items()}


@dataclass
class Applied:
    files: dict[str, bytes]
    """The tree after the operations."""
    done: list[str]
    """A line per operation."""
    moved: dict[str, str]
    """New path → old path of the files a move took along (they keep their mode)."""


def apply(files: Mapping[str, bytes], operations: Iterable[AnyOperation]) -> Applied:
    """The files after the operations, in order. The first that cannot be done raises `EditError`, and then
    nothing is applied."""
    out = dict(files)
    done: list[str] = []
    moved: dict[str, str] = {}
    for i, op in enumerate(operations):
        tree = read_tree(out)
        try:
            if isinstance(op, AddNode):
                done.append(_add(out, tree, op))
            elif isinstance(op, UpdateNode):
                done.append(_update(out, tree, op))
            elif isinstance(op, MoveNode):
                done.append(_move(out, tree, op, moved))
            elif isinstance(op, DeleteNode):
                done.append(_delete(out, tree, op))
            else:
                done.append(_set_setting(out, tree, op))
        except EditError as exc:
            if i:
                raise EditError(
                    exc.status, f"operation {i + 1} ({op.op}): {exc.message}", exc.action
                ) from exc
            raise
    return Applied(out, done, {new: old for new, old in moved.items() if new in out})
