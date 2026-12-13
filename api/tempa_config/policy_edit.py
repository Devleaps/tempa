"""Structured edits of a config's policy bundles (TEMPA-087): `policies/<bundle>/` with its rule files, its
Rego unit tests (`*_test.rego`) and its sample events (`samples.yaml`).

tempa-web's policy editor and the MCP tools change a draft's bundles with operations, as the asset editors do
(`asset_edit`, TEMPA-086): `create_bundle` makes the folder with a starter rule file in the bundle's package,
`put_policy_file`/`rename_policy_file`/`delete_policy_file` change its files, `put_sample`/`delete_sample`
change its samples, `rename_bundle` moves the folder, renames the package in its files (and `data.<bundle>`
wherever the config's own bundles import it) and updates every node's `policies` setting (`add`, `bundles`
and `remove`), `delete_bundle` removes it (refused while a node names it unless forced). The draft validates
the result like any file change, so a rule file that does not compile is an issue on its line, not a refusal.
A library pack's bundles (`packs/<id>/policies/`) are read-only (422, action `subscription`). Pure: no I/O.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from tempa_config import samples as samples_format
from tempa_config.asset_edit import (
    MAX_INLINE,
    Reference,
    complete_tree,
    rewrite_setting_references,
    setting_references,
)
from tempa_config.model import PACKS_DIR, TEST_SUFFIX, is_test_file
from tempa_config.samples import SAMPLES_FILE, Sample
from tempa_config.tree_edit import EditError, Tree, read_tree

POLICIES = "policies"
SETTING = "policies"
"""The node setting whose lists name bundles."""
LISTS = ("add", "bundles", "remove")
"""`bundles:` is the same as `add:` for policies (docs/config.md)."""
BUNDLE_NAME = r"[a-z][a-z0-9_]*"
"""A bundle's name is its Rego package: an identifier (no hyphens)."""
MAX_NAME = 64
MAX_FILE_PATH = 200
MAX_OPERATIONS = 50
REGO_KEYWORDS = frozenset(
    {
        "as",
        "contains",
        "data",
        "default",
        "else",
        "every",
        "false",
        "if",
        "import",
        "in",
        "input",
        "not",
        "null",
        "package",
        "some",
        "true",
        "with",
    }
)
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_PATTERN = re.compile(rf"(?:{PACKS_DIR}/(?P<pack>[^/]+)/)?{POLICIES}/(?P<bundle>[^/]+)/(?P<file>.+)")
FileKind = Literal["rule", "test", "samples", "other"]


# --- operations -------------------------------------------------------------------------------------------


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateBundle(_Op):
    """A new bundle: `policies/<name>/<name>.rego` with a starter rule in package `<name>`."""

    op: Literal["create_bundle"]
    name: str = Field(min_length=1, max_length=MAX_NAME)


class PutPolicyFile(_Op):
    """Add or replace a file of a bundle: a rule file (`*.rego`), a unit test (`*_test.rego`) or
    `samples.yaml`. `content` null on a new file writes a starter for its kind; `create` refuses an existing
    file. A rule file in a bundle that does not exist yet creates the bundle."""

    op: Literal["put_policy_file"]
    bundle: str = Field(min_length=1, max_length=MAX_NAME)
    file: str = Field(min_length=1, max_length=MAX_FILE_PATH)
    content: str | None = Field(default=None, max_length=MAX_INLINE)
    create: bool = False


class RenamePolicyFile(_Op):
    op: Literal["rename_policy_file"]
    bundle: str = Field(min_length=1, max_length=MAX_NAME)
    file: str = Field(min_length=1, max_length=MAX_FILE_PATH)
    to: str = Field(min_length=1, max_length=MAX_FILE_PATH)


class DeletePolicyFile(_Op):
    """Delete a file of a bundle; its last rule file goes only with the bundle (`delete_bundle`)."""

    op: Literal["delete_policy_file"]
    bundle: str = Field(min_length=1, max_length=MAX_NAME)
    file: str = Field(min_length=1, max_length=MAX_FILE_PATH)


class RenameBundle(_Op):
    """Rename a bundle: its folder, the package in its files (and `data.<name>` in the config's bundles),
    its `<name>.rego` and `<name>_test.rego`, and every node's `policies` setting that names it."""

    op: Literal["rename_bundle"]
    name: str = Field(min_length=1, max_length=MAX_NAME)
    to: str = Field(min_length=1, max_length=MAX_NAME)


class DeleteBundle(_Op):
    """Delete a bundle's folder. Refused while a node's `policies` setting names it, unless `force`: then it
    goes out of those settings too."""

    op: Literal["delete_bundle"]
    name: str = Field(min_length=1, max_length=MAX_NAME)
    force: bool = False


class PutSample(_Op):
    """Add a sample event to the bundle's `samples.yaml` (made when missing), or replace the one with the same
    name."""

    op: Literal["put_sample"]
    bundle: str = Field(min_length=1, max_length=MAX_NAME)
    sample: Sample


class DeleteSample(_Op):
    op: Literal["delete_sample"]
    bundle: str = Field(min_length=1, max_length=MAX_NAME)
    name: str = Field(min_length=1, max_length=200)


PolicyOperation = Annotated[
    CreateBundle
    | PutPolicyFile
    | RenamePolicyFile
    | DeletePolicyFile
    | RenameBundle
    | DeleteBundle
    | PutSample
    | DeleteSample,
    Field(discriminator="op"),
]
AnyPolicyOperation = (
    CreateBundle
    | PutPolicyFile
    | RenamePolicyFile
    | DeletePolicyFile
    | RenameBundle
    | DeleteBundle
    | PutSample
    | DeleteSample
)


# --- where bundles are ------------------------------------------------------------------------------------


def folder_of(name: str, pack: str | None = None) -> str:
    return f"{PACKS_DIR}/{pack}/{POLICIES}/{name}" if pack else f"{POLICIES}/{name}"


def file_kind(file: str) -> FileKind:
    if file == SAMPLES_FILE:
        return "samples"
    if is_test_file(file):
        return "test"
    return "rule" if file.endswith(".rego") else "other"


@dataclass(frozen=True)
class Bundle:
    """A bundle in the files: its name, library pack (None: the config's own) and files (relative to its
    folder)."""

    name: str
    pack: str | None
    files: tuple[str, ...]

    @property
    def folder(self) -> str:
        return folder_of(self.name, self.pack)

    def path(self, file: str) -> str:
        return f"{self.folder}/{file}"

    def of_kind(self, kind: FileKind) -> list[str]:
        return [f for f in self.files if file_kind(f) == kind]


def scan(files: Iterable[str]) -> list[Bundle]:
    """Every bundle the files have, the config's own and the library packs', by name (own first)."""
    found: dict[tuple[str, str | None], list[str]] = {}
    for path in files:
        if match := _PATTERN.fullmatch(path):
            found.setdefault((match["bundle"], match["pack"]), []).append(match["file"])
    return sorted(
        (Bundle(name, pack, tuple(sorted(rels))) for (name, pack), rels in found.items()),
        key=lambda b: (b.name, b.pack or ""),
    )


def _find(files: Mapping[str, bytes], name: str) -> Bundle | None:
    return next((b for b in scan(files) if b.name == name and b.pack is None), None)


def _pack_of(files: Mapping[str, bytes], name: str) -> str | None:
    return next((b.pack for b in scan(files) if b.name == name and b.pack is not None), None)


def _read_only(name: str, pack: str) -> EditError:
    return EditError(
        422,
        f"policy bundle {name} comes from library pack {pack} ({PACKS_DIR}/{pack}/): a pack's files change "
        "only through a pack update (TEMPA-118); add your own bundle under another name",
        action="subscription",
    )


def _own(files: Mapping[str, bytes], name: str) -> Bundle:
    """The config's own bundle (404 when there is none; 422 `subscription` when only a pack has it)."""
    found = _find(files, name) if "/" not in name else None
    if found is not None:
        return found
    pack = _pack_of(files, name) if "/" not in name else None
    if pack is not None:
        raise _read_only(name, pack)
    raise EditError(404, f"no policy bundle '{name}' in this draft")


def _valid_name(name: str) -> str:
    if len(name) > MAX_NAME or not re.fullmatch(BUNDLE_NAME, name):
        raise EditError(
            422,
            f"'{name}' is not a valid bundle name: it is the Rego package, so lowercase letters, digits and "
            f"underscores, starting with a letter, at most {MAX_NAME} characters",
        )
    if name in REGO_KEYWORDS or name.endswith("_test"):
        raise EditError(422, f"'{name}' cannot be a bundle name: it is a Rego keyword or a test package")
    return name


def _taken(files: Mapping[str, bytes], name: str) -> None:
    if _find(files, name) is not None:
        raise EditError(409, f"policy bundle {name} exists already ({folder_of(name)}/)")
    pack = _pack_of(files, name)
    if pack is not None:
        raise EditError(
            409, f"library pack {pack} has a policy bundle named {name}: bundles share one namespace"
        )


def _valid_file(file: str) -> str:
    segments = file.split("/")
    if len(file) > MAX_FILE_PATH or not all(_SEGMENT.fullmatch(s) for s in segments):
        raise EditError(422, f"'{file}' is not a file name in the bundle's folder")
    if file_kind(file) == "other":
        raise EditError(422, f"a bundle holds .rego files and {SAMPLES_FILE}, not {file}")
    if file_kind(file) == "samples" and "/" in file:
        raise EditError(422, f"{SAMPLES_FILE} sits in the bundle's folder itself")
    return file


# --- starters -----------------------------------------------------------------------------------------------


def starter_rule(name: str) -> str:
    """A first rule file in the bundle's package: it compiles, builds to WebAssembly, explains the input."""
    return f"""package {name}

import rego.v1

# Rules on shell commands. input.parsed is one command of the line (every part of &&, ;, | and $( ) is
# checked on its own): executable, subcommand, arguments, flags and options.
# A decision is {{"action": "allow" | "ask" | "deny", "reason": "..."}}; the strictest one wins.
# Test the bundle in the Policies tab: unit tests in {name}_test.rego, sample events in {SAMPLES_FILE}.
# Each rule's METADATA says what it checks; the evidence report's appendix lists it (docs/policies.md).

# METADATA
# title: example-tool delete
# description: example-tool delete removes data, so a person confirms it first.
# custom:
#   decision: ask
decisions contains decision if {{
\tinput.parsed.executable == "example-tool"
\tinput.parsed.subcommand == "delete"
\tdecision := {{"action": "ask", "reason": "example-tool delete removes data: confirm it first"}}
}}
"""


def starter_test(name: str) -> str:
    """A first unit test for `opa test`: the input is what the engine's parser makes of one command."""
    return f"""package {name}_test

import rego.v1

import data.{name}

command(executable, subcommand) := {{"parsed": {{
\t"executable": executable,
\t"subcommand": subcommand,
\t"arguments": [],
\t"flags": [],
\t"options": {{}},
}}}}

test_example_delete_asks if {{
\tdecisions := {name}.decisions with input as command("example-tool", "delete")
\t{{d.action | some d in decisions}} == {{"ask"}}
}}

test_other_commands_have_no_opinion if {{
\tcount({name}.decisions) == 0 with input as command("ls", null)
}}
"""


def starter_samples(name: str) -> str:
    return f"""# Sample events for {name}: evaluated against a node's profile on every change to a draft.
# Each one: a command (or tool, kind, type, input), and what it should get (expect, reason, policy_ids).
samples:
  - name: example-tool delete asks
    command: example-tool delete everything
    expect: ask
    policy_ids: [{name}]
"""


def _starter(bundle: str, file: str) -> str:
    kind = file_kind(file)
    if kind == "test":
        return starter_test(bundle)
    if kind == "samples":
        return starter_samples(bundle)
    return f"package {bundle}\n\nimport rego.v1\n"


# --- samples.yaml -----------------------------------------------------------------------------------------


def _text(path: str, data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise EditError(409, f"{path} is not UTF-8 text: fix it in the Files tab first") from None


def _samples_of(path: str, data: bytes | None) -> tuple[str, samples_format.Parsed]:
    text = _text(path, data) if data is not None else ""
    parsed = samples_format.parse(text)
    if parsed.file is None and parsed.problems:
        problem = parsed.problems[0]
        where = f"{path}:{problem.line}" if problem.line else path
        raise EditError(409, f"{where}: {problem.message}: fix it first, then add samples")
    return text, parsed


def _dump_samples(node: str | None, items: list[Sample], header: str) -> str:
    body: dict[str, Any] = {"node": node} if node else {}
    body["samples"] = [samples_format.dump_sample(s) for s in items]
    text = yaml.safe_dump(body, sort_keys=False, allow_unicode=True, default_flow_style=False, width=4096)
    return header + text


def _header(text: str) -> str:
    """The comment lines a samples.yaml starts with (kept when the file is written again)."""
    lines = []
    for line in text.splitlines(keepends=True):
        if not line.startswith("#"):
            break
        lines.append(line)
    return "".join(lines)


def _appended(text: str, parsed: samples_format.Parsed, sample: Sample) -> str | None:
    """`text` with the sample added at the end of its `samples:` list, keeping the rest as written; None
    when the list is not the file's last block (then the file is written again)."""
    assert parsed.file is not None
    if not parsed.lines or parsed.lines[0] is None:
        return None
    first = text.splitlines()[parsed.lines[0] - 1]
    indent = first[: len(first) - len(first.lstrip())]
    if not first.lstrip().startswith("- "):
        return None
    item = yaml.safe_dump(
        [samples_format.dump_sample(sample)], sort_keys=False, allow_unicode=True, width=4096
    )
    block = "".join(indent + line if line.strip() else line for line in item.splitlines(keepends=True))
    candidate = text + ("" if text.endswith("\n") else "\n") + block
    check = samples_format.parse(candidate)
    if check.file is None or check.file.samples != [*parsed.file.samples, sample]:
        return None
    if check.file.node != parsed.file.node:
        return None
    return candidate


def _put_sample(files: dict[str, bytes], op: PutSample) -> str:
    bundle = _own(files, op.bundle)
    path = bundle.path(SAMPLES_FILE)
    text, parsed = _samples_of(path, files.get(path))
    current = parsed.file or samples_format.SamplesFile()
    names = [s.name for s in current.samples]
    if op.sample.name in names:
        if current.samples[names.index(op.sample.name)] == op.sample:
            return f"sample '{op.sample.name}' of {op.bundle} is unchanged"
        items = [op.sample if s.name == op.sample.name else s for s in current.samples]
        files[path] = _dump_samples(current.node, items, _header(text)).encode()
        return f"changed sample '{op.sample.name}' of {op.bundle} ({path})"
    if len(names) >= samples_format.MAX_SAMPLES:
        raise EditError(422, f"{path} has {samples_format.MAX_SAMPLES} samples already")
    appended = _appended(text, parsed, op.sample) if current.samples else None
    header = _header(text) or f"# Sample events for {op.bundle} (TEMPA-087).\n"
    files[path] = (appended or _dump_samples(current.node, [*current.samples, op.sample], header)).encode()
    return f"added sample '{op.sample.name}' to {op.bundle} ({path})"


def _delete_sample(files: dict[str, bytes], op: DeleteSample) -> str:
    bundle = _own(files, op.bundle)
    path = bundle.path(SAMPLES_FILE)
    if path not in files:
        raise EditError(404, f"policy bundle {op.bundle} has no {SAMPLES_FILE}")
    text, parsed = _samples_of(path, files[path])
    current = parsed.file or samples_format.SamplesFile()
    kept = [s for s in current.samples if s.name != op.name]
    if len(kept) == len(current.samples):
        raise EditError(404, f"{path} has no sample '{op.name}'")
    files[path] = _dump_samples(current.node, kept, _header(text)).encode()
    return f"removed sample '{op.name}' from {op.bundle}"


# --- the operations ---------------------------------------------------------------------------------------


def _create(files: dict[str, bytes], op: CreateBundle) -> str:
    name = _valid_name(op.name)
    _taken(files, name)
    folder = folder_of(name)
    if any(p.startswith(folder + "/") for p in files):
        raise EditError(409, f"{folder}/ has files already")
    files[f"{folder}/{name}.rego"] = starter_rule(name).encode()
    return f"added policy bundle {name} ({folder}/{name}.rego)"


def _put_file(files: dict[str, bytes], op: PutPolicyFile) -> str:
    file = _valid_file(op.file)
    if _find(files, op.bundle) is None and _pack_of(files, op.bundle) is None and file_kind(file) == "rule":
        # A rule file in a bundle that does not exist yet makes the bundle (as a file write would).
        _valid_name(op.bundle)
        content = op.content if op.content is not None else starter_rule(op.bundle)
        files[f"{folder_of(op.bundle)}/{file}"] = content.encode()
        return f"added policy bundle {op.bundle} ({folder_of(op.bundle)}/{file})"
    bundle = _own(files, op.bundle)
    path = bundle.path(file)
    exists = path in files
    if exists and op.create:
        raise EditError(409, f"{path} exists already")
    if op.content is None and exists:
        raise EditError(422, f"put_policy_file of {path} needs its content")
    content = op.content if op.content is not None else _starter(op.bundle, file)
    if exists and files[path] == content.encode():
        return f"{path} is unchanged"
    files[path] = content.encode()
    return f"{'changed' if exists else 'added'} {path}"


def _rename_file(files: dict[str, bytes], op: RenamePolicyFile) -> str:
    bundle = _own(files, op.bundle)
    if op.file not in bundle.files:
        raise EditError(404, f"policy bundle {op.bundle} has no file {op.file}")
    to = _valid_file(op.to)
    if to == op.file:
        return f"{bundle.path(op.file)} is named {to} already"
    if bundle.path(to) in files:
        raise EditError(409, f"{bundle.path(to)} exists already")
    if file_kind(op.file) == "rule" and len(bundle.of_kind("rule")) == 1 and file_kind(to) != "rule":
        raise EditError(409, f"{op.file} is the last rule file of {op.bundle}: a bundle needs one")
    files[bundle.path(to)] = files.pop(bundle.path(op.file))
    return f"renamed {bundle.path(op.file)} to {bundle.path(to)}"


def _delete_file(files: dict[str, bytes], op: DeletePolicyFile) -> str:
    bundle = _own(files, op.bundle)
    if op.file not in bundle.files:
        raise EditError(404, f"policy bundle {op.bundle} has no file {op.file}")
    if file_kind(op.file) == "rule" and len(bundle.of_kind("rule")) == 1:
        raise EditError(
            409, f"{op.file} is the last rule file of {op.bundle}: delete the bundle instead (delete_bundle)"
        )
    del files[bundle.path(op.file)]
    return f"deleted {bundle.path(op.file)}"


def renamed_source(source: str, old: str, new: str) -> str:
    """A Rego file with package `old` (or `old_test`) and `data.old` references renamed to `new`; where the
    file imports `data.old` without `as`, also the `old.` it refers to the import by."""
    name = re.escape(old)
    source = re.sub(
        rf"^(\s*package\s+){name}(_test)?(?=$|[\s.#])",
        lambda m: f"{m.group(1)}{new}{m.group(2) or ''}",
        source,
        flags=re.MULTILINE,
    )
    imported = re.search(rf"^\s*import\s+data\.{name}\s*(?:#.*)?$", source, flags=re.MULTILINE)
    source = re.sub(rf"\bdata\.{name}\b", f"data.{new}", source)
    if imported:
        source = re.sub(rf"(?<![\w.]){name}(?=\.)", new, source)
    return source


def _renamed_file(file: str, old: str, new: str) -> str:
    if file == f"{old}.rego":
        return f"{new}.rego"
    if file == f"{old}{TEST_SUFFIX}":
        return f"{new}{TEST_SUFFIX}"
    return file


def _complete(files: Mapping[str, bytes]) -> Tree:
    return complete_tree(files, "policy bundle")


def _rename(files: dict[str, bytes], op: RenameBundle, moved: dict[str, str]) -> str:
    bundle = _own(files, op.name)
    to = _valid_name(op.to)
    if to == op.name:
        return f"policy bundle {op.name} is named {to} already"
    _taken(files, to)
    tree = _complete(files)
    for file in bundle.files:
        old_path = bundle.path(file)
        new_path = f"{folder_of(to)}/{_renamed_file(file, op.name, to)}"
        files[new_path] = files.pop(old_path)
        moved[new_path] = moved.pop(old_path, old_path)
    for other in scan(files):
        if other.pack is not None:
            continue
        for file in other.files:
            path = other.path(file)
            if file_kind(file) in ("rule", "test"):
                text = _text(path, files[path])
                changed = renamed_source(text, op.name, to)
                if changed != text:
                    files[path] = changed.encode()
    nodes = rewrite_setting_references(files, tree, SETTING, op.name, to, LISTS)
    message = f"renamed policy bundle {op.name} to {to} ({folder_of(to)}/)"
    return message + (f"; updated the policies of {', '.join(nodes)}" if nodes else "")


def _delete(files: dict[str, bytes], op: DeleteBundle) -> str:
    bundle = _own(files, op.name)
    tree = _complete(files)
    refs = setting_references(tree, SETTING, op.name, LISTS)
    if refs and not op.force:
        used = ", ".join(f"{r.node} ({r.list})" for r in refs)
        raise EditError(
            409,
            f"policy bundle {op.name} is used by {used}: take it out of those settings first, or delete it "
            "with force (the references go too)",
        )
    for file in bundle.files:
        del files[bundle.path(file)]
    nodes = rewrite_setting_references(files, tree, SETTING, op.name, None, LISTS) if refs else []
    message = f"deleted policy bundle {op.name} ({len(bundle.files)} files)"
    return message + (f"; took it out of the policies of {', '.join(nodes)}" if nodes else "")


@dataclass
class Applied:
    files: dict[str, bytes]
    done: list[str]
    moved: dict[str, str]
    """New path → old path of the files a rename moved (they keep their mode)."""


def _one(files: dict[str, bytes], op: AnyPolicyOperation, moved: dict[str, str]) -> str:
    if isinstance(op, CreateBundle):
        return _create(files, op)
    if isinstance(op, PutPolicyFile):
        return _put_file(files, op)
    if isinstance(op, RenamePolicyFile):
        line = _rename_file(files, op)
        bundle = folder_of(op.bundle)
        moved[f"{bundle}/{op.to}"] = moved.pop(f"{bundle}/{op.file}", f"{bundle}/{op.file}")
        return line
    if isinstance(op, DeletePolicyFile):
        return _delete_file(files, op)
    if isinstance(op, RenameBundle):
        return _rename(files, op, moved)
    if isinstance(op, DeleteBundle):
        return _delete(files, op)
    if isinstance(op, PutSample):
        return _put_sample(files, op)
    return _delete_sample(files, op)


def apply(files: Mapping[str, bytes], operations: Iterable[AnyPolicyOperation]) -> Applied:
    """The files after the operations, in order. The first that cannot be done raises `EditError`, and then
    nothing is applied."""
    out = dict(files)
    done: list[str] = []
    moved: dict[str, str] = {}
    for i, op in enumerate(operations):
        try:
            done.append(_one(out, op, moved))
        except EditError as exc:
            if i:
                raise EditError(
                    exc.status, f"operation {i + 1} ({op.op}): {exc.message}", exc.action
                ) from exc
            raise
    return Applied(out, done, {new: old for new, old in moved.items() if new in out})


# --- reading bundles --------------------------------------------------------------------------------------


def _references(files: Mapping[str, bytes]) -> tuple[dict[str, list[Reference]], bool]:
    try:
        tree = read_tree(files)
    except EditError:
        return {}, False
    names = {b.name for b in scan(files)}
    return {name: setting_references(tree, SETTING, name, LISTS) for name in names}, True


def _samples_count(bundle: Bundle, files: Mapping[str, bytes]) -> int | None:
    data = files.get(bundle.path(SAMPLES_FILE))
    if data is None:
        return None
    try:
        parsed = samples_format.parse(data.decode("utf-8"))
    except UnicodeDecodeError:
        return None
    return len(parsed.file.samples) if parsed.file is not None else None


def _summary(files: Mapping[str, bytes], bundle: Bundle, refs: list[Reference]) -> dict[str, Any]:
    return {
        "name": bundle.name,
        "folder": bundle.folder,
        "pack": bundle.pack,
        "read_only": bundle.pack is not None,
        "files": [
            {"file": f, "path": bundle.path(f), "kind": file_kind(f), "size": len(files[bundle.path(f)])}
            for f in bundle.files
        ],
        "rules": len(bundle.of_kind("rule")),
        "tests": len(bundle.of_kind("test")),
        "samples": _samples_count(bundle, files),
        "used_by": [r.json() for r in refs],
    }


def list_bundles(files: Mapping[str, bytes]) -> dict[str, Any]:
    """Every bundle with its files, library pack and the nodes whose `policies` setting names it
    (`references` false when tenant.yaml does not load)."""
    refs, known = _references(files)
    return {
        "bundles": [_summary(files, b, refs.get(b.name, [])) for b in scan(files)],
        "references": known,
    }


def get_file(files: Mapping[str, bytes], bundle: str, file: str) -> dict[str, Any]:
    """One file of a bundle for the editor (the config's own, else a library pack's, read-only). 404 when
    there is none."""
    found = next((b for b in scan(files) if b.name == bundle and file in b.files), None)
    if found is None:
        raise EditError(404, f"no file {file} in policy bundle '{bundle}' of this draft")
    data = files[found.path(file)]
    try:
        content: str | None = data.decode("utf-8") if len(data) <= MAX_INLINE else None
    except UnicodeDecodeError:
        content = None
    return {
        "bundle": found.name,
        "file": file,
        "path": found.path(file),
        "kind": file_kind(file),
        "pack": found.pack,
        "read_only": found.pack is not None,
        "size": len(data),
        "content": content,
    }


def bundle_modules(files: Mapping[str, bytes], name: str | None = None) -> dict[str, str]:
    """The Rego files (rules and tests) of every bundle, by path, for `opa test` (`name`: only that bundle's
    tests, with every bundle's rules, which they may import)."""
    out: dict[str, str] = {}
    for bundle in scan(files):
        for file in bundle.files:
            kind = file_kind(file)
            if kind == "rule" or (kind == "test" and (name is None or bundle.name == name)):
                try:
                    out[bundle.path(file)] = files[bundle.path(file)].decode("utf-8")
                except UnicodeDecodeError:
                    continue
    return out


def unit_test_files(files: Mapping[str, bytes], name: str | None = None) -> list[str]:
    """The paths of the unit test files of a bundle (all bundles for None)."""
    return [b.path(f) for b in scan(files) if name is None or b.name == name for f in b.of_kind("test")]


def samples_files(files: Mapping[str, bytes], name: str | None = None) -> list[tuple[str, str]]:
    """(bundle, path) of every bundle's samples.yaml (the config's own; packs have none)."""
    return [
        (b.name, b.path(SAMPLES_FILE))
        for b in scan(files)
        if b.pack is None and SAMPLES_FILE in b.files and (name is None or b.name == name)
    ]


def folder_path(path: str) -> tuple[str, str] | None:
    """(bundle, file) of a path in a bundle's folder (own or a pack's)."""
    match = _PATTERN.fullmatch(path)
    return (match["bundle"], match["file"]) if match else None
