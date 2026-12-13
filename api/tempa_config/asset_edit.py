"""Structured edits of a config's assets (TEMPA-086): standards, skills with their files, commands,
subagents and MCP endpoint registrations as operations.

tempa-web's asset editors and the MCP tools change a draft's assets with operations instead of files:
`put_asset` writes an asset in its kind's layout (frontmatter and body for the Markdown kinds, the
registration for an MCP endpoint, extra files in a skill's folder), `rename_asset` moves it and updates every
node setting that names it, `delete_asset` removes it (refused while a node names it unless forced, and then
those references go too). The draft validates the result as for any file change, so the validator stays the
one judge of a config; the operations refuse only what can never be right: a bad name, a name in use, a skill
or subagent without a description, an MCP endpoint the schema refuses, a library pack's asset
(`packs/<id>/`, TEMPA-118: read-only, action `subscription`).

**Frontmatter.** A Markdown asset's frontmatter is edited as fields and its body as text. The body is
written as given, byte for byte, with the blank lines between frontmatter and body kept; frontmatter whose
fields did not change keeps its text, changed frontmatter is written by PyYAML with `name` and `description`
first. A node file a rename or a forced delete rewrites is written in the tree editor's fixed form
(`tree_edit.dump_file`). Pure: no I/O.
"""

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tempa_config.model import NAME, PACKS_DIR, McpFile
from tempa_config.tree_edit import EditError, Tree, read_tree, write_node
from tempa_config.yaml_lines import safe_load

AssetKind = Literal["standard", "skill", "command", "agent", "mcp"]
KINDS: tuple[str, ...] = ("standard", "skill", "command", "agent", "mcp")
SETTING_KEY: dict[str, str] = {
    "standard": "standards",
    "skill": "skills",
    "command": "commands",
    "agent": "agents",
    "mcp": "mcp",
}
"""The node setting whose `add`/`remove` lists name assets of a kind; also the kind's folder."""
LABEL = {
    "standard": "standard",
    "skill": "skill",
    "command": "command",
    "agent": "subagent",
    "mcp": "MCP endpoint",
}
LAYOUT = {
    "standard": "standards/<name>.md",
    "skill": "skills/<name>/SKILL.md",
    "command": "commands/<name>.md",
    "agent": "agents/<name>.md",
    "mcp": "mcp/<name>.yaml",
}
CONTENT_KINDS: tuple[str, ...] = ("standard", "skill", "command", "agent")
"""The kinds a standards owner writes (`config.edit_content`, TEMPA-280): content, not an MCP endpoint (where
an agent sends its calls)."""
NAMED = ("skill", "agent")
"""Kinds whose frontmatter carries the asset's own name (Agent Skills; Claude Code subagents): Tempa keeps it
equal to the file's or folder's name, and a description is required."""
SKILL_MD = "SKILL.md"
MAX_NAME = 64
MAX_DESCRIPTION = 1024
"""Agent Skills' limit for a description; used for every kind."""
MAX_FILE_PATH = 200
MAX_INLINE = 256 * 1024
"""A file larger than this is listed, not sent: edit it in the Files tab."""
REFERENCE_LISTS = ("add", "remove")
FRONT_KEYS = ("name", "description")
MCP_KEYS = ("name", "description", "url", "auth", "tools")
MAX_OPERATIONS = 50

_PATTERNS = {
    "standard": re.compile(rf"(?:{PACKS_DIR}/(?P<pack>[^/]+)/)?standards/(?P<name>[^/]+)\.md"),
    "skill": re.compile(rf"(?:{PACKS_DIR}/(?P<pack>[^/]+)/)?skills/(?P<name>[^/]+)/SKILL\.md"),
    "command": re.compile(rf"(?:{PACKS_DIR}/(?P<pack>[^/]+)/)?commands/(?P<name>[^/]+)\.md"),
    "agent": re.compile(rf"(?:{PACKS_DIR}/(?P<pack>[^/]+)/)?agents/(?P<name>[^/]+)\.md"),
    "mcp": re.compile(rf"(?:{PACKS_DIR}/(?P<pack>[^/]+)/)?mcp/(?P<name>[^/]+)\.yaml"),
}


# --- operations -------------------------------------------------------------------------------------------


class McpEndpoint(BaseModel):
    """An MCP endpoint registration as a form: `mcp/<name>.yaml` (`model.McpFile`) without its name, which is
    the asset's."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(
        max_length=2048, description="the server's URL, https:// (http:// only for a local test server)"
    )
    auth: Literal["tempa-device", "per-user", "none"] = Field(
        default="tempa-device",
        description="tempa-device: Tempa's proxy calls with the tenant's shared credential for it (if any); "
        "per-user: each developer signs in to the server once, through Tempa (OAuth); none: no auth",
    )
    scope: str | None = Field(
        default=None, max_length=500, description="per-user only: the OAuth scope to ask for (default read)"
    )
    tools: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(
        default=None, description="the tools an agent may call; null: every tool the server offers"
    )
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION)


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PutAsset(_Op):
    """Create or change an asset. Markdown kinds take `frontmatter` (all its fields: it replaces the old ones)
    and `body` (the text after the frontmatter, written as given); an MCP endpoint takes `endpoint`; a skill
    also takes `files`, extra files of its folder (path relative to the folder → text, or null to remove one).
    Fields left out keep what the asset has. `create` refuses when the asset exists already."""

    op: Literal["put_asset"]
    kind: AssetKind
    name: str = Field(min_length=1, max_length=MAX_NAME)
    create: bool = False
    frontmatter: dict[str, Any] | None = None
    body: str | None = None
    endpoint: McpEndpoint | None = None
    files: dict[str, str | None] | None = None


class RenameAsset(_Op):
    """Rename an asset: its file (a skill: its folder), the name inside it, and every node setting that names
    it, in one change."""

    op: Literal["rename_asset"]
    kind: AssetKind
    name: str = Field(min_length=1, max_length=200)
    to: str = Field(min_length=1, max_length=MAX_NAME)


class DeleteAsset(_Op):
    """Delete an asset (a skill: its whole folder). Refused while a node's setting names it, unless `force`:
    then the asset goes out of those settings too."""

    op: Literal["delete_asset"]
    kind: AssetKind
    name: str = Field(min_length=1, max_length=200)
    force: bool = False


AssetOperation = Annotated[PutAsset | RenameAsset | DeleteAsset, Field(discriminator="op")]
AnyAssetOperation = PutAsset | RenameAsset | DeleteAsset


# --- where assets are -------------------------------------------------------------------------------------


def asset_path(kind: str, name: str, pack: str | None = None) -> str:
    """The asset's main file: `standards/<name>.md`, `skills/<name>/SKILL.md`, ..., under `packs/<pack>/` for
    a library pack's."""
    root = f"{PACKS_DIR}/{pack}/" if pack else ""
    if kind == "skill":
        return f"{root}skills/{name}/{SKILL_MD}"
    if kind == "mcp":
        return f"{root}mcp/{name}.yaml"
    return f"{root}{SETTING_KEY[kind]}/{name}.md"


def content_path(path: str) -> bool:
    """Whether a config file belongs to the content kinds' folders (`standards/`, `skills/`, `commands/`,
    `agents/`), which `config.edit_content` may change; never a library pack's, a node's or `tenant.yaml`."""
    folder, _, rest = path.partition("/")
    return bool(rest) and folder in {SETTING_KEY[kind] for kind in CONTENT_KINDS}


@dataclass(frozen=True)
class Found:
    """An asset in the files: its kind, name, main file and library pack (None: the config's own)."""

    kind: str
    name: str
    path: str
    pack: str | None

    @property
    def folder(self) -> str | None:
        """A skill's folder, where its other files are."""
        return posixpath.dirname(self.path) if self.kind == "skill" else None

    def paths(self, files: Iterable[str]) -> list[str]:
        """Every file of the asset: the main file, and for a skill everything in its folder."""
        folder = self.folder
        if folder is None:
            return [self.path]
        return sorted(p for p in files if p.startswith(folder + "/"))

    def extras(self, files: Iterable[str]) -> list[str]:
        """A skill's other files, relative to its folder."""
        folder = self.folder
        if folder is None:
            return []
        return [p[len(folder) + 1 :] for p in self.paths(files) if p != self.path]


def scan(files: Iterable[str]) -> list[Found]:
    """Every asset the files define, the config's own and the library packs', by kind and name (own first)."""
    found = []
    for path in files:
        for kind, pattern in _PATTERNS.items():
            if match := pattern.fullmatch(path):
                found.append(Found(kind, match["name"], path, match["pack"]))
    return sorted(found, key=lambda f: (KINDS.index(f.kind), f.name, f.pack or ""))


def pack_of(files: Iterable[str], kind: str, name: str) -> str | None:
    """The library pack that has an asset of this kind and name, if any."""
    for found in scan(files):
        if found.kind == kind and found.name == name and found.pack is not None:
            return found.pack
    return None


def _read_only(kind: str, name: str, pack: str) -> EditError:
    return EditError(
        422,
        f"{LABEL[kind]} {name} comes from library pack {pack} ({PACKS_DIR}/{pack}/): a pack's files change "
        f"only through a pack update (TEMPA-118); add your own {LABEL[kind]} under another name",
        action="subscription",
    )


def _own(files: Mapping[str, bytes], kind: str, name: str) -> Found:
    """The config's own asset (404 when there is none; 422 `subscription` when only a library pack has it)."""
    if name and "/" not in name:
        path = asset_path(kind, name)
        if path in files:
            return Found(kind, name, path, None)
        pack = pack_of(files, kind, name)
        if pack is not None:
            raise _read_only(kind, name, pack)
    raise EditError(404, f"no {LABEL[kind]} '{name}' in this draft")


def _valid_name(kind: str, name: str) -> str:
    if len(name) > MAX_NAME or not re.fullmatch(NAME, name):
        raise EditError(
            422,
            f"'{name}' is not a valid {LABEL[kind]} name: lowercase letters, digits and hyphens, starting "
            f"with a letter or digit, at most {MAX_NAME} characters",
        )
    return name


def _taken(files: Mapping[str, bytes], kind: str, name: str) -> None:
    """409 when the name is in use: the config's own asset, its folder, or a library pack's asset (one
    namespace: the validator refuses a name both have)."""
    path = asset_path(kind, name)
    folder = posixpath.dirname(path) if kind == "skill" else None
    if path in files or (folder is not None and any(p.startswith(folder + "/") for p in files)):
        raise EditError(409, f"{LABEL[kind]} {name} exists already ({folder + '/' if folder else path})")
    pack = pack_of(files, kind, name)
    if pack is not None:
        raise EditError(
            409,
            f"library pack {pack} has a {LABEL[kind]} named {name}: assets share one namespace, "
            "choose another",
        )


# --- references from the nodes' settings ------------------------------------------------------------------


@dataclass(frozen=True)
class Reference:
    """A node whose setting names the asset, in its `add` or `remove` list."""

    node: str
    list: str

    def json(self) -> dict[str, str]:
        return {"node": self.node, "list": self.list}


def _setting(entry: Any, key: str) -> dict[str, Any] | None:
    settings = entry.data.get("settings")
    if not isinstance(settings, dict):
        return None
    value = settings.get(key)
    return value if isinstance(value, dict) else None


def references(tree: Tree, kind: str, name: str) -> list[Reference]:
    """The nodes whose settings name the asset, in tree order."""
    return setting_references(tree, SETTING_KEY[kind], name)


def setting_references(
    tree: Tree, key: str, name: str, lists: tuple[str, ...] = REFERENCE_LISTS
) -> list[Reference]:
    """The nodes whose setting `key` names `name` in one of its `lists`, in tree order."""
    out: list[Reference] = []
    for entry in tree.nodes.values():
        setting = _setting(entry, key)
        for listed in lists if setting is not None else ():
            items = setting.get(listed) if setting is not None else None
            if isinstance(items, list) and name in items:
                out.append(Reference(entry.id, listed))
    return out


def all_references(tree: Tree) -> dict[tuple[str, str], list[Reference]]:
    """(kind, name) → the nodes that name it, for every asset kind."""
    out: dict[tuple[str, str], list[Reference]] = {}
    for entry in tree.nodes.values():
        for kind in KINDS:
            setting = _setting(entry, SETTING_KEY[kind])
            for listed in REFERENCE_LISTS if setting is not None else ():
                items = setting.get(listed) if setting is not None else None
                for item in items if isinstance(items, list) else []:
                    if isinstance(item, str):
                        out.setdefault((kind, item), []).append(Reference(entry.id, listed))
    return out


def _rewrite_references(
    files: dict[str, bytes], tree: Tree, kind: str, old: str, new: str | None
) -> list[str]:
    """Replace `old` by `new` (or drop it, for None) in every node's `add`/`remove` lists of the kind's
    setting, writing the node files that change. The ids of those nodes."""
    return rewrite_setting_references(files, tree, SETTING_KEY[kind], old, new)


def rewrite_setting_references(
    files: dict[str, bytes],
    tree: Tree,
    key: str,
    old: str,
    new: str | None,
    lists: tuple[str, ...] = REFERENCE_LISTS,
) -> list[str]:
    """`_rewrite_references` for any list setting `key` and the `lists` it names items in."""
    changed: list[str] = []
    for entry in tree.nodes.values():
        setting = _setting(entry, key)
        if setting is None:
            continue
        hit = False
        for listed in lists:
            items = setting.get(listed)
            if not isinstance(items, list) or old not in items:
                continue
            kept = [new if item == old else item for item in items] if new else [i for i in items if i != old]
            kept = list(dict.fromkeys(kept))
            if kept:
                setting[listed] = kept
            else:
                del setting[listed]
            hit = True
        if hit:
            write_node(files, entry)
            changed.append(entry.id)
    return changed


def _complete_tree(files: Mapping[str, bytes], kind: str) -> Tree:
    """The tree, when every node file loads: a rename or delete must see every setting that could name the
    asset (409 otherwise)."""
    return complete_tree(files, LABEL[kind])


def complete_tree(files: Mapping[str, bytes], label: str) -> Tree:
    """`_complete_tree` for an item named `label` in messages (a policy bundle, TEMPA-087)."""
    tree = read_tree(files)
    if tree.broken:
        file, why = tree.broken[0]
        raise EditError(
            409,
            f"{file} does not load ({why}): fix it in the Files tab first, so every node that names the "
            f"{label} can be updated",
        )
    return tree


# --- Markdown with frontmatter ----------------------------------------------------------------------------


@dataclass
class Markdown:
    """A Markdown file split the way the loader reads it: frontmatter fields, the frontmatter's text as
    written, the blank lines after it, and the body."""

    meta: dict[str, Any] | None
    """The frontmatter's fields; None when it does not parse (`error` says why)."""
    head: str | None
    """The frontmatter's lines as written, between the `---` lines; None when the file has none."""
    gap: str
    body: str
    error: str | None = None


def split_markdown(text: str) -> Markdown:
    """Frontmatter and body, so that `join_markdown` of the parts gives `text` back byte for byte."""
    if not text.startswith("---\n"):
        return Markdown({}, None, "", text)
    end = text.find("\n---", 4)
    if end == -1:
        raise EditError(409, "its frontmatter is not closed with ---: fix it in the Files tab first")
    head = text[4 : end + 1]
    rest = text[end + 4 :]
    if rest.startswith("\n"):
        rest = rest[1:]
    elif rest:
        raise EditError(
            409, "the --- that closes its frontmatter is not a line of its own: fix it in the Files tab"
        )
    body = rest.lstrip("\n")
    gap = rest[: len(rest) - len(body)]
    try:
        loaded = safe_load(head)
    except yaml.YAMLError as exc:
        return Markdown(
            None, head, gap, body, f"its frontmatter is not valid YAML ({str(exc).splitlines()[0]})"
        )
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        return Markdown(None, head, gap, body, "its frontmatter is not a mapping")
    return Markdown({str(k): v for k, v in loaded.items()}, head, gap, body)


def jsonable(value: Any) -> Any:
    """YAML's values as JSON has them (a date becomes its text)."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def dump_frontmatter(meta: Mapping[str, Any]) -> str:
    """Frontmatter fields as YAML lines: `name` and `description` first, the others in their order."""
    ordered = {k: meta[k] for k in FRONT_KEYS if k in meta} | {
        k: v for k, v in meta.items() if k not in FRONT_KEYS
    }
    return yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, default_flow_style=False, width=4096)


def join_markdown(head: str | None, gap: str, body: str) -> str:
    """A Markdown file from its frontmatter's text (None: no frontmatter), the blank lines and the body."""
    return body if head is None else f"---\n{head}---\n{gap}{body}"


def _text(path: str, data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise EditError(409, f"{path} is not UTF-8 text: fix it in the Files tab first") from None


def _check_meta(kind: str, name: str, meta: dict[str, Any]) -> dict[str, Any]:
    if kind in NAMED:
        given = meta.get("name")
        if given is not None and given != name:
            raise EditError(
                422,
                f"the frontmatter name of {LABEL[kind]} {name} must be '{name}': "
                f"rename the {LABEL[kind]} instead",
            )
        meta = {"name": name} | {k: v for k, v in meta.items() if k != "name"}
    if any(not key.strip() for key in meta):
        raise EditError(422, "a frontmatter field needs a name")
    description = meta.get("description")
    if description is not None and not isinstance(description, str):
        raise EditError(422, "the frontmatter description must be text")
    if isinstance(description, str) and len(description) > MAX_DESCRIPTION:
        raise EditError(422, f"the frontmatter description is longer than {MAX_DESCRIPTION} characters")
    if kind in NAMED and not (isinstance(description, str) and description.strip()):
        why = "Agent Skills format" if kind == "skill" else "the harness shows it to choose the subagent"
        raise EditError(422, f"a {LABEL[kind]} needs a description in its frontmatter ({why})")
    return meta


def _markdown(path: str, data: bytes | None) -> Markdown:
    if data is None:
        return Markdown({}, None, "", "")
    try:
        return split_markdown(_text(path, data))
    except EditError as exc:
        raise EditError(exc.status, f"{path}: {exc.message}") from exc


def _put_markdown(files: dict[str, bytes], op: PutAsset, path: str) -> None:
    old = _markdown(path, files.get(path))
    if op.frontmatter is None and old.meta is None:
        raise EditError(
            409,
            f"{path}: {old.error}: send all its frontmatter fields to replace it, or fix it in the Files tab",
        )
    meta = _check_meta(
        op.kind, op.name, dict(op.frontmatter if op.frontmatter is not None else old.meta or {})
    )
    body = op.body if op.body is not None else old.body
    if not meta:
        files[path] = body.encode()
        return
    keep = old.head is not None and old.meta is not None and jsonable(old.meta) == jsonable(meta)
    head = old.head if keep else dump_frontmatter(meta)
    gap = old.gap if old.head is not None else ("\n" if body else "")
    files[path] = join_markdown(head, gap, body).encode()


def _skill_file(rel: str) -> str:
    segments = rel.split("/")
    if (
        not rel
        or len(rel) > MAX_FILE_PATH
        or "\\" in rel
        or any(s in ("", ".", "..") for s in segments)
        or any(ord(c) < 32 for c in rel)
    ):
        raise EditError(422, f"'{rel}' is not a relative path in the skill's folder")
    if rel == SKILL_MD:
        raise EditError(422, f"{SKILL_MD} is the skill itself: send its frontmatter and body instead")
    return rel


def _put_skill_files(files: dict[str, bytes], name: str, changes: Mapping[str, str | None]) -> list[str]:
    folder = posixpath.dirname(asset_path("skill", name))
    notes: list[str] = []
    for rel, content in changes.items():
        path = f"{folder}/{_skill_file(rel)}"
        if content is None:
            if files.pop(path, None) is None:
                raise EditError(404, f"skill {name} has no file {rel}")
            notes.append(f"removed {rel}")
        else:
            notes.append(f"{'changed' if path in files else 'added'} {rel}")
            files[path] = content.encode()
    return notes


# --- MCP endpoint registrations ---------------------------------------------------------------------------


class _FlowList(list[Any]):
    """A list written on one line: `tools: [search, fetch]`."""


class _Dumper(yaml.SafeDumper):
    pass


def _represent_flow_list(dumper: yaml.SafeDumper, data: _FlowList) -> yaml.Node:
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)


_Dumper.add_representer(_FlowList, _represent_flow_list)


def dump_mcp(data: Mapping[str, Any]) -> str:
    """`mcp/<name>.yaml` in a fixed form: name, description, url, auth, tools (on one line), then any other
    key."""
    ordered = {k: data[k] for k in MCP_KEYS if k in data} | {
        k: v for k, v in data.items() if k not in MCP_KEYS
    }
    if isinstance(ordered.get("tools"), list):
        ordered["tools"] = _FlowList(ordered["tools"])
    return yaml.dump(
        ordered, Dumper=_Dumper, sort_keys=False, default_flow_style=False, allow_unicode=True, width=4096
    )


def endpoint_file(name: str, endpoint: McpEndpoint) -> dict[str, Any]:
    """The registration as `mcp/<name>.yaml` holds it, checked against the validator's schema (422)."""
    data: dict[str, Any] = {"name": name}
    description = (endpoint.description or "").strip()
    if description:
        data["description"] = description
    data |= {"url": endpoint.url.strip(), "auth": endpoint.auth}
    if endpoint.scope is not None:
        data["scope"] = endpoint.scope.strip()
    if endpoint.tools is not None:
        data["tools"] = list(dict.fromkeys(t.strip() for t in endpoint.tools))
    try:
        McpFile.model_validate(data)
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(p) for p in error["loc"])
        raise EditError(422, f"endpoint.{where}: {error['msg']}") from exc
    return data


def _put_mcp(files: dict[str, bytes], op: PutAsset, path: str) -> None:
    if op.endpoint is None:
        raise EditError(422, "an MCP endpoint needs endpoint: its url, auth, tools and description")
    files[path] = dump_mcp(endpoint_file(op.name, op.endpoint)).encode()


# --- the operations ---------------------------------------------------------------------------------------


def _put(files: dict[str, bytes], op: PutAsset) -> str:
    label = LABEL[op.kind]
    name = _valid_name(op.kind, op.name)
    path = asset_path(op.kind, name)
    exists = path in files
    if exists and op.create:
        raise EditError(409, f"{label} {name} exists already ({path})")
    if not exists and (pack := pack_of(files, op.kind, name)) is not None:
        if op.create:
            _taken(files, op.kind, name)
        raise _read_only(op.kind, name, pack)
    markdown = (op.frontmatter, op.body)
    if op.kind == "mcp" and (any(v is not None for v in markdown) or op.files is not None):
        raise EditError(
            422,
            "an MCP endpoint takes endpoint (url, auth, tools, description), not frontmatter, body or files",
        )
    if op.kind != "mcp" and op.endpoint is not None:
        raise EditError(422, f"a {label} takes frontmatter and body, not endpoint")
    if op.kind != "skill" and op.files is not None:
        raise EditError(422, f"only a skill has files besides its own: a {label} is one file")
    if exists and op.endpoint is None and op.files is None and all(v is None for v in markdown):
        raise EditError(422, f"put_asset of {label} {name} needs something to change")
    before = dict(files)
    notes: list[str] = []
    if op.kind == "mcp":
        _put_mcp(files, op, path)
    elif exists and all(v is None for v in markdown):
        pass  # only the skill's other files change
    else:
        _put_markdown(files, op, path)
    if op.files:
        notes = _put_skill_files(files, name, op.files)
    if files == before:
        return f"{label} {name} is unchanged"
    suffix = f"; {', '.join(notes)}" if notes else ""
    return f"{'changed' if exists else 'added'} {label} {name} ({path}){suffix}"


def _renamed(kind: str, path: str, data: bytes, old: str, new: str) -> bytes:
    """The asset's main file with its own name changed: a skill's or subagent's frontmatter name (and any
    other Markdown asset's that carried the old name), an MCP registration's `name`."""
    text = _text(path, data)
    if kind == "mcp":
        try:
            loaded = safe_load(text)
        except yaml.YAMLError:
            loaded = None
        if not isinstance(loaded, dict):
            raise EditError(409, f"{path} is not a YAML mapping: fix it in the Files tab first")
        return dump_mcp(loaded | {"name": new}).encode()
    parts = _markdown(path, data)
    if parts.meta is None:
        if kind in NAMED:
            raise EditError(409, f"{path}: {parts.error}: fix it in the Files tab first")
        return data
    if kind not in NAMED and parts.meta.get("name") != old:
        return data
    meta = {"name": new} | {k: v for k, v in parts.meta.items() if k != "name"}
    return join_markdown(
        dump_frontmatter(meta), parts.gap if parts.head is not None else "\n", parts.body
    ).encode()


def _rename(files: dict[str, bytes], op: RenameAsset, moved: dict[str, str]) -> str:
    label = LABEL[op.kind]
    found = _own(files, op.kind, op.name)
    to = _valid_name(op.kind, op.to)
    if to == op.name:
        return f"{label} {op.name} is named {to} already"
    _taken(files, op.kind, to)
    tree = _complete_tree(files, op.kind)
    target = asset_path(op.kind, to)
    old_root = found.folder or found.path
    new_root = posixpath.dirname(target) if found.folder else target
    for path in found.paths(files):
        new_path = new_root + path[len(old_root) :]
        files[new_path] = files.pop(path)
        moved[new_path] = moved.pop(path, path)
    files[target] = _renamed(op.kind, target, files[target], op.name, to)
    nodes = _rewrite_references(files, tree, op.kind, op.name, to)
    message = f"renamed {label} {op.name} to {to} ({target})"
    if nodes:
        message += f"; updated the settings of {', '.join(nodes)}"
    if op.kind == "mcp":
        message += (
            f"; the tenant's mcp_urls entry and secret mcp_credential:{op.name} go by name: move them too "
            "if it has them"
        )
    return message


def _delete(files: dict[str, bytes], op: DeleteAsset) -> str:
    label = LABEL[op.kind]
    found = _own(files, op.kind, op.name)
    tree = _complete_tree(files, op.kind)
    refs = references(tree, op.kind, op.name)
    if refs and not op.force:
        used = ", ".join(f"{r.node} ({r.list})" for r in refs)
        raise EditError(
            409,
            f"{label} {op.name} is used by {used}: take it out of those settings first, or delete it with "
            "force (the references go too)",
        )
    gone = found.paths(files)
    for path in gone:
        del files[path]
    nodes = _rewrite_references(files, tree, op.kind, op.name, None) if refs else []
    message = f"deleted {label} {op.name}" + (f" ({len(gone)} files)" if len(gone) > 1 else "")
    return message + (f"; took it out of the settings of {', '.join(nodes)}" if nodes else "")


@dataclass
class Applied:
    files: dict[str, bytes]
    """The tree after the operations."""
    done: list[str]
    """A line per operation."""
    moved: dict[str, str]
    """New path → old path of the files a rename moved (they keep their mode)."""


def apply(files: Mapping[str, bytes], operations: Iterable[AnyAssetOperation]) -> Applied:
    """The files after the operations, in order. The first that cannot be done raises `EditError`, and then
    nothing is applied."""
    out = dict(files)
    done: list[str] = []
    moved: dict[str, str] = {}
    for i, op in enumerate(operations):
        try:
            if isinstance(op, PutAsset):
                done.append(_put(out, op))
            elif isinstance(op, RenameAsset):
                done.append(_rename(out, op, moved))
            else:
                done.append(_delete(out, op))
        except EditError as exc:
            if i:
                raise EditError(
                    exc.status, f"operation {i + 1} ({op.op}): {exc.message}", exc.action
                ) from exc
            raise
    return Applied(out, done, {new: old for new, old in moved.items() if new in out})


# --- reading assets ---------------------------------------------------------------------------------------


def kinds_json() -> list[dict[str, Any]]:
    """What the editors need to know per kind: its label, file layout, the node setting that names it, the
    frontmatter fields it requires, and the MCP endpoint form's JSON Schema."""
    return [
        {
            "kind": kind,
            "label": LABEL[kind],
            "layout": LAYOUT[kind],
            "setting": SETTING_KEY[kind],
            "format": "yaml" if kind == "mcp" else "markdown",
            "required": ["name", "description"] if kind in NAMED else [],
            "files": kind == "skill",
            **({"schema": McpEndpoint.model_json_schema()} if kind == "mcp" else {}),
        }
        for kind in KINDS
    ]


def _description(found: Found, data: bytes) -> str | None:
    try:
        text = data.decode("utf-8")
        if found.kind == "mcp":
            loaded = safe_load(text)
            meta = loaded if isinstance(loaded, dict) else {}
        else:
            meta = split_markdown(text).meta or {}
    except (UnicodeDecodeError, yaml.YAMLError, EditError):
        return None
    description = meta.get("description")
    return description if isinstance(description, str) else None


def _summary(files: Mapping[str, bytes], found: Found, refs: list[Reference]) -> dict[str, Any]:
    return {
        "kind": found.kind,
        "name": found.name,
        "path": found.path,
        "folder": found.folder,
        "pack": found.pack,
        "read_only": found.pack is not None,
        "description": _description(found, files[found.path]),
        "files": [{"path": rel, "size": len(files[f"{found.folder}/{rel}"])} for rel in found.extras(files)],
        "used_by": [r.json() for r in refs],
    }


def list_assets(files: Mapping[str, bytes]) -> dict[str, Any]:
    """Every asset with its file(s), library pack, description and the nodes whose settings name it
    (`references` false when tenant.yaml does not load: then nobody is known to use anything)."""
    try:
        refs = all_references(read_tree(files))
        known = True
    except EditError:
        refs, known = {}, False
    return {
        "assets": [_summary(files, found, refs.get((found.kind, found.name), [])) for found in scan(files)],
        "references": known,
    }


def _content(data: bytes) -> str | None:
    if len(data) > MAX_INLINE:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _endpoint(path: str, text: str) -> dict[str, Any]:
    """An MCP registration's fields for the form (what it has, also when it is not valid) and why it is
    not."""
    try:
        loaded = safe_load(text)
    except yaml.YAMLError as exc:
        return {"endpoint": None, "error": f"{path} is not valid YAML ({str(exc).splitlines()[0]})"}
    if not isinstance(loaded, dict):
        return {"endpoint": None, "error": f"{path} is not a YAML mapping"}
    endpoint = {
        "url": loaded.get("url"),
        "auth": loaded.get("auth", "tempa-device"),
        "tools": loaded.get("tools"),
        "description": loaded.get("description"),
    } | ({"scope": loaded["scope"]} if loaded.get("scope") is not None else {})
    try:
        McpFile.model_validate(loaded)
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(p) for p in error["loc"]) or "file"
        return {"endpoint": jsonable(endpoint), "error": f"{path}: {where}: {error['msg']}"}
    return {"endpoint": jsonable(endpoint), "error": None}


def get_asset(files: Mapping[str, bytes], kind: str, name: str) -> dict[str, Any]:
    """One asset for its editor: the config's own, else a library pack's (read-only). Markdown kinds with
    their frontmatter fields and body; a skill with its other files' text; an MCP endpoint with its
    registration as the form's fields. 404 when there is no such asset."""
    candidates = [f for f in scan(files) if f.kind == kind and f.name == name]
    if not candidates:
        raise EditError(404, f"no {LABEL.get(kind, kind)} '{name}' in this draft")
    found = candidates[0]
    try:
        refs = references(read_tree(files), kind, name)
    except EditError:
        refs = []
    data = files[found.path]
    text = _content(data)
    body: dict[str, Any] = _summary(files, found, refs) | {"content": text, "error": None}
    if text is None:
        body["error"] = f"{found.path} is not UTF-8 text or too large to edit here: use the Files tab"
    elif kind == "mcp":
        body |= _endpoint(found.path, text)
    else:
        try:
            parts = split_markdown(text)
        except EditError as exc:
            body |= {"frontmatter": None, "body": None, "error": f"{found.path}: {exc.message}"}
        else:
            body |= {
                "frontmatter": jsonable(parts.meta) if parts.meta is not None else None,
                "body": parts.body,
                "error": parts.error,
            }
    if found.folder is not None:
        body["files"] = [
            {
                "path": rel,
                "size": len(files[f"{found.folder}/{rel}"]),
                "content": _content(files[f"{found.folder}/{rel}"]),
            }
            for rel in found.extras(files)
        ]
    return body
