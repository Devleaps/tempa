"""Library packs (TEMPA-117): a versioned set of standards, skills, commands, agents, policy bundles and MCP
templates that Tempa (or later a partner) publishes for tenants to take into their config.

A pack is a folder with the layout of a config repo subset:

    pack.yaml                   id, name, publisher, version, changelog, requires, contents, defaults
    README.md                   optional
    standards/<name>.md
    skills/<name>/SKILL.md      (other files in the folder ship with the skill)
    commands/<name>.md
    agents/<name>.md
    policies/<bundle>/*.rego
    mcp/<name>.yaml             an MCP *template*: placeholders the subscriber fills

`load_and_validate_pack` reads and checks it with the config repo's own asset loaders and Rego compile check,
plus the pack's rules: the contents list matches the files, the changelog has the version, default settings
name only the pack's assets, MCP templates declare every placeholder, nothing tenant-specific (no tenant or
node files, no Entra ids, none of the `forbidden` terms) and the config store's size caps (TEMPA-078). Pure:
no database, no network. `schema/pack.json` describes `pack.yaml` for editors and the generated types.
"""

import datetime
import gzip
import io
import re
import stat
import tarfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tempa_config.issues import Issue
from tempa_config.loader import Loader
from tempa_config.model import (
    COLLECTION_KEYS,
    PACK_ID,
    PLACEHOLDER,
    PLACEHOLDER_NAME,
    PRIVATE_HOSTS,
    SEMVER,
    AssetDef,
    BundleDef,
    ItemName,
    McpCredential,
    McpTemplate,
    McpTemplateFile,
    Name,
    Placeholder,
    Semver,
    parse_settings,
)
from tempa_config.validate import check_policy_bundles
from tempa_config.yaml_lines import line_of

__all__ = [
    "PACK_ID",
    "PLACEHOLDER",
    "PLACEHOLDER_NAME",
    "PRIVATE_HOSTS",
    "SEMVER",
    "McpCredential",
    "McpTemplate",
    "McpTemplateFile",
    "Placeholder",
]

MANIFEST = "pack.yaml"
PUBLISHER = r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
"""`tempa` for the installation's own packs, else the publishing tenant's id."""
INSTALLATION_PUBLISHER = "tempa"

# The config store's caps (TEMPA-078, `tempa_api.services.config_store`): a pack is stored the same way.
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PACK_BYTES = 32 * 1024 * 1024
MAX_FILES = 5000

TOP_LEVEL = {"standards", "skills", "commands", "agents", "policies", "mcp"}
TOP_FILES = {MANIFEST, "README.md"}
TENANT_FILES = {"tenant.yaml", "nodes", "steps.yaml", "CODEOWNERS"}
"""A tenant's own config: never part of a pack."""
TENANT_ONLY_SETTINGS = {"work_board"}
"""Settings that are a tenant's decision (naming people on the work board needs its DPIA), never a default."""
UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
"""An Entra group, directory or object id: tenant-specific by nature."""


def semver_key(version: str) -> tuple[Any, ...]:
    """Sort key for a semver: a pre-release sorts before its release (`1.0.0-rc.1` < `1.0.0`)."""
    match = re.match(SEMVER, version)
    if match is None:
        raise ValueError(f"'{version}' is not a semantic version like 1.2.0")
    major, minor, patch = (int(match.group(i)) for i in (1, 2, 3))
    pre = match.group(4)
    if pre is None:
        return (major, minor, patch, 1, ())
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre[1:].split("."))
    return (major, minor, patch, 0, parts)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChangelogEntry(_Strict):
    version: Semver
    date: datetime.date | None = None
    changes: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(min_length=1)


class PackRequires(_Strict):
    tempa: Semver | None = None
    """The oldest Tempa (tempa-api) version the pack works with."""


class PackContents(_Strict):
    standards: list[Name] = []
    skills: list[Name] = []
    commands: list[Name] = []
    agents: list[Name] = []
    policies: list[ItemName] = []
    """Policy bundles: Rego packages, so underscores are allowed."""
    mcp: list[Name] = []


class PackDefaults(_Strict):
    settings: dict[str, Any] = {}
    """Settings with modes, as in a node.yaml, that a subscriber can adopt; naming only the pack's assets."""


class PackFile(_Strict):
    """`pack.yaml`."""

    id: Annotated[str, Field(pattern=PACK_ID)]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    description: Annotated[str, Field(max_length=2000)] = ""
    publisher: Annotated[str, Field(pattern=PUBLISHER)] = INSTALLATION_PUBLISHER
    version: Semver
    changelog: list[ChangelogEntry] = Field(min_length=1)
    """Newest first; the first entry is this version."""
    requires: PackRequires = PackRequires()
    contents: PackContents = PackContents()
    defaults: PackDefaults | None = None

    @model_validator(mode="after")
    def _changelog(self) -> "PackFile":
        versions = [e.version for e in self.changelog]
        if len(set(versions)) != len(versions):
            raise ValueError("changelog: every version at most once")
        if versions[0] != self.version:
            raise ValueError(f"changelog: the first (newest) entry must be this version, {self.version}")
        keys = [semver_key(v) for v in versions]
        if keys != sorted(keys, reverse=True):
            raise ValueError("changelog: newest version first")
        return self


class PackModel(BaseModel):
    """A loaded, valid pack."""

    manifest: PackFile
    standards: dict[str, AssetDef] = {}
    skills: dict[str, AssetDef] = {}
    commands: dict[str, AssetDef] = {}
    agents: dict[str, AssetDef] = {}
    policies: dict[str, BundleDef] = {}
    mcp: dict[str, McpTemplate] = {}

    def assets(self) -> dict[str, list[str]]:
        """The asset names by kind, as `contents` lists them."""
        return {
            "standards": sorted(self.standards),
            "skills": sorted(self.skills),
            "commands": sorted(self.commands),
            "agents": sorted(self.agents),
            "policies": sorted(self.policies),
            "mcp": sorted(self.mcp),
        }


# --- loading ------------------------------------------------------------------------------------------------


def _files(root: Path) -> tuple[list[Path], list[Issue]]:
    """Every regular file under `root` (`.git` skipped), and issues for links and other non-files."""
    files: list[Path] = []
    issues: list[Issue] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.parts[0] == ".git":
            continue
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            issues.append(Issue(rel.as_posix(), None, "a symbolic link; a pack has regular files only"))
        elif stat.S_ISREG(info.st_mode):
            files.append(path)
        elif not stat.S_ISDIR(info.st_mode):
            issues.append(Issue(rel.as_posix(), None, "not a regular file"))
    return files, issues


def _check_layout(root: Path, files: Iterable[Path]) -> list[Issue]:
    """Only a pack's own files, each where the config repo layout puts it, within the caps."""
    issues: list[Issue] = []
    total = 0
    count = 0
    for path in files:
        rel = path.relative_to(root)
        where = rel.as_posix()
        size = path.stat().st_size
        total += size
        count += 1
        if size > MAX_FILE_BYTES:
            issues.append(Issue(where, None, f"larger than {MAX_FILE_BYTES // 1024 // 1024} MiB"))
        top = rel.parts[0]
        if top in TENANT_FILES:
            issues.append(
                Issue(where, None, "a pack holds no tenant config (tenant.yaml, nodes/, steps.yaml)")
            )
        elif len(rel.parts) == 1:
            if top not in TOP_FILES:
                issues.append(
                    Issue(where, None, f"not part of a pack (allowed: {', '.join(sorted(TOP_FILES))})")
                )
        elif top not in TOP_LEVEL:
            issues.append(Issue(where, None, f"not part of a pack (folders: {', '.join(sorted(TOP_LEVEL))})"))
        elif top in ("standards", "commands", "agents") and (len(rel.parts) != 2 or rel.suffix != ".md"):
            issues.append(Issue(where, None, f"{top}/ holds <name>.md files only"))
        elif top == "mcp" and (len(rel.parts) != 2 or rel.suffix != ".yaml"):
            issues.append(Issue(where, None, "mcp/ holds <name>.yaml templates only"))
        elif top == "policies" and (len(rel.parts) < 3 or rel.suffix != ".rego"):
            issues.append(Issue(where, None, "policies/ holds <bundle>/*.rego files only"))
        elif top == "skills" and len(rel.parts) < 3:
            issues.append(Issue(where, None, "skills/ holds <name>/SKILL.md folders only"))
    if count > MAX_FILES:
        issues.append(Issue("(pack)", None, f"more than {MAX_FILES} files"))
    if total > MAX_PACK_BYTES:
        issues.append(Issue("(pack)", None, f"larger than {MAX_PACK_BYTES // 1024 // 1024} MiB in all"))
    return issues


def _check_contents(manifest: PackFile, model: PackModel, data: Any) -> list[Issue]:
    issues: list[Issue] = []
    found = model.assets()
    for kind, listed in manifest.contents.model_dump().items():
        line = line_of(data, ("contents", kind))
        for name in sorted(set(listed) - set(found[kind])):
            issues.append(Issue(MANIFEST, line, f"contents.{kind}: '{name}' has no files in the pack"))
        for name in sorted(set(found[kind]) - set(listed)):
            issues.append(Issue(MANIFEST, line, f"contents.{kind}: '{name}' is in the pack but not listed"))
        if len(set(listed)) != len(listed):
            issues.append(Issue(MANIFEST, line, f"contents.{kind}: a name is listed twice"))
    return issues


def _check_defaults(manifest: PackFile, data: Any) -> list[Issue]:
    if manifest.defaults is None:
        return []
    issues: list[Issue] = []
    contents = manifest.contents.model_dump()
    for key, value in manifest.defaults.settings.items():
        line = line_of(data, ("defaults", "settings", key))
        where = f"defaults.settings.{key}"
        if key in TENANT_ONLY_SETTINGS:
            issues.append(Issue(MANIFEST, line, f"{where}: a tenant's own decision, not a pack default"))
            continue
        try:
            setting = parse_settings({key: value})[key]
        except (ValueError, ValidationError) as exc:
            message = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
            issues.append(Issue(MANIFEST, line, f"{where}: {message}"))
            continue
        if key in COLLECTION_KEYS:
            names = [*getattr(setting, "add", []), *getattr(setting, "remove", [])]
            for name in names:
                if name not in contents[key]:
                    issues.append(Issue(MANIFEST, line, f"{where}: '{name}' is not in the pack's contents"))
    return issues


def _check_references(root: Path, files: Iterable[Path], forbidden: Sequence[str]) -> list[Issue]:
    """Nothing that belongs to one tenant: Entra ids, and the publisher's own names (`forbidden`)."""
    issues: list[Issue] = []
    terms = [(t, re.compile(rf"(?<![a-z0-9]){re.escape(t.lower())}(?![a-z0-9])")) for t in forbidden if t]
    for path in files:
        where = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            issues.append(Issue(where, None, "file is not UTF-8 text"))
            continue
        match = UUID.search(text)
        if match is not None:
            line = text.count("\n", 0, match.start()) + 1
            issues.append(
                Issue(where, line, "a tenant-specific id (an Entra group, directory or object id) in a pack")
            )
        lowered = text.lower()
        for term, pattern in terms:
            found = pattern.search(lowered)
            if found is not None:
                line = text.count("\n", 0, found.start()) + 1
                issues.append(Issue(where, line, f"mentions '{term}': a pack is not about one tenant"))
    return issues


def load_and_validate_pack(root: Path, forbidden: Sequence[str] = ()) -> tuple[PackModel | None, list[Issue]]:
    """Load the pack at `root`. The model is None when any error was found.

    `forbidden`: words a pack must not contain (case-insensitive, whole words), such as the name of the
    organisation whose config the pack was taken from (TEMPA-119).
    """
    files, issues = _files(root)
    issues += _check_layout(root, files)
    manifest_path = root / MANIFEST
    if not manifest_path.is_file():
        return None, [Issue(MANIFEST, None, "pack.yaml is missing"), *issues]
    loader = Loader(root)
    data = loader.read_yaml(manifest_path)
    manifest = loader.parse(PackFile, data, manifest_path) if data is not None else None
    assets: dict[str, Any] = {
        "standards": loader.load_markdown_assets("standards"),
        "skills": loader.load_skills(),
        "commands": loader.load_markdown_assets("commands"),
        "agents": loader.load_markdown_assets("agents", require_description=True),
        "policies": loader.load_policies(),
        "mcp": loader.load_mcp_templates(),
    }
    issues += loader.issues
    issues += check_policy_bundles(assets["policies"])
    issues += _check_references(root, files, forbidden)
    if manifest is None:
        return None, issues
    model = PackModel(manifest=manifest, **assets)
    issues += _check_contents(manifest, model, data)
    issues += _check_defaults(manifest, data)
    if any(i.level == "error" for i in issues):
        return None, issues
    return model, issues


# --- archives -----------------------------------------------------------------------------------------------


def write_pack_archive(root: Path, manifest: PackFile, out_dir: Path) -> Path:
    """Write the pack at `root` as `<out_dir>/<id>-<version>.tar.gz`, the archive an operator publishes
    (`POST /v1/operator/library/packs`), with its files under one top folder `<id>/`.

    Reproducible: the same files give the same bytes (sorted entries, no times, owners or extended
    attributes), so an archive can be compared with a published version. Validate the pack first."""
    files, issues = _files(root)
    if issues:
        raise ValueError(f"{root}: {issues[0]}")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{manifest.id}-{manifest.version}.tar.gz"
    buffer = io.BytesIO()
    with (
        gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as tar,
    ):
        for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
            data = path.read_bytes()
            info = tarfile.TarInfo(f"{manifest.id}/{path.relative_to(root).as_posix()}")
            info.size = len(data)
            info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    target.write_bytes(buffer.getvalue())
    return target
