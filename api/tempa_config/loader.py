"""Reads a config repo from disk into a `ConfigModel`, collecting issues instead of stopping at the first."""

import hashlib
import json
import re
import stat
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from tempa_config import samples as samples_format
from tempa_config.issues import Issue
from tempa_config.model import (
    DEFAULT_STEPS,
    NAME,
    PACK_KINDS,
    PACK_LOCK,
    PACKS_DIR,
    PLACEHOLDER,
    AssetDef,
    BundleDef,
    ConfigModel,
    McpDef,
    McpFile,
    McpTemplate,
    McpTemplateFile,
    NodeDef,
    NodeFile,
    PackLockFile,
    PackRef,
    StepsFile,
    TenantDef,
    TenantFile,
    fill_template,
    is_test_file,
    parse_duration,
    parse_settings,
    public_host,
)
from tempa_config.samples import SAMPLES_FILE
from tempa_config.yaml_lines import LineDict, YamlError, line_of, load_yaml

M = TypeVar("M", bound=BaseModel)


def content_hash(content: str, files: dict[str, str] | None = None) -> str:
    digest = hashlib.sha256(content.encode())
    for name in sorted(files or {}):
        digest.update(b"\0" + name.encode() + b"\0" + (files or {})[name].encode())
    return "sha256:" + digest.hexdigest()


def split_frontmatter(text: str) -> tuple[dict[str, Any], int]:
    """Return the YAML frontmatter of a markdown file (or {}) and the line it ends on."""
    if not text.startswith("---\n"):
        return {}, 0
    end = text.find("\n---", 4)
    if end == -1:
        raise YamlError("frontmatter is not closed with ---", 1)
    data = load_yaml(text[4:end]) or {}
    if not isinstance(data, dict):
        raise YamlError("frontmatter must be a mapping", 2)
    return data, text.count("\n", 0, end) + 1


class Loader:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.issues: list[Issue] = []

    # --- helpers --------------------------------------------------------------------------------------

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def error(self, path: Path | str, line: int | None, message: str) -> None:
        file = path if isinstance(path, str) else self.rel(path)
        self.issues.append(Issue(file, line, message))

    def read_text(self, path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            self.error(path, None, "file is not UTF-8 text")
            return None

    def read_yaml(self, path: Path) -> Any:
        text = self.read_text(path)
        if text is None:
            return None
        try:
            return load_yaml(text)
        except YamlError as exc:
            self.error(path, exc.line, exc.message)
            return None

    def parse(self, model: type[M], data: Any, path: Path) -> M | None:
        if not isinstance(data, dict):
            self.error(path, 1, "file must contain a YAML mapping")
            return None
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            for err in exc.errors():
                loc = tuple(err["loc"])
                where = ".".join(str(p) for p in loc) or "file"
                self.error(path, line_of(data, loc), f"{where}: {err['msg']}")
            return None

    def settings(self, data: Any, path: Path) -> dict[str, Any]:
        raw = data.get("settings") if isinstance(data, dict) else None
        settings: dict[str, Any] = {}
        for key, value in (raw or {}).items():
            try:
                settings.update(parse_settings({key: value}))
            except (ValueError, ValidationError) as exc:
                message = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
                self.error(path, line_of(data, ("settings", key)), f"settings.{key}: {message}")
        return settings

    # --- sections -------------------------------------------------------------------------------------

    def load(self) -> ConfigModel | None:
        tenant_path = self.root / "tenant.yaml"
        if not tenant_path.is_file():
            self.error("tenant.yaml", None, "tenant.yaml is missing")
            return None
        tenant_data = self.read_yaml(tenant_path)
        tenant = self.parse(TenantFile, tenant_data, tenant_path) if tenant_data is not None else None
        if tenant is None:
            return None

        root_node = NodeDef(
            id=tenant.id,
            kind="tenant",
            name=tenant.name,
            parent=None,
            path=[tenant.id],
            groups=tenant.groups,
            settings=self.settings(tenant_data, tenant_path),
            source="tenant.yaml",
            lines=_key_lines(tenant_data),
        )
        nodes = {tenant.id: root_node}
        self.load_nodes(self.root / "nodes", root_node, nodes)

        assets: dict[str, dict[str, Any]] = {
            "standards": self.load_markdown_assets("standards"),
            "skills": self.load_skills(),
            "commands": self.load_markdown_assets("commands"),
            "agents": self.load_markdown_assets("agents", require_description=True),
            "mcp": self.load_mcp(),
            "policies": self.load_policies(),
        }
        packs = self.load_packs(assets)
        return ConfigModel(
            tenant=TenantDef(
                id=tenant.id,
                name=tenant.name,
                default_node=tenant.default_node,
                profile_ttl_seconds=parse_duration(tenant.profile_ttl),
                retention_days=tenant.retention_days,
            ),
            nodes=nodes,
            standards=assets["standards"],
            skills=assets["skills"],
            commands=assets["commands"],
            agents=assets["agents"],
            mcp=assets["mcp"],
            policies=assets["policies"],
            steps=self.load_steps(),
            packs=packs,
        )

    def load_steps(self) -> StepsFile:
        """`steps.yaml` at the root, else the default SDLC model. An invalid file is an error."""
        path = self.root / "steps.yaml"
        if not path.is_file():
            return DEFAULT_STEPS
        data = self.read_yaml(path)
        parsed = self.parse(StepsFile, data, path) if data is not None else None
        return parsed or DEFAULT_STEPS

    def load_nodes(self, directory: Path, parent: NodeDef, nodes: dict[str, NodeDef]) -> None:
        if not directory.is_dir():
            return
        for child in sorted(p for p in directory.iterdir() if p.is_dir()):
            node_file = child / "node.yaml"
            if not node_file.is_file():
                # Folders without node.yaml just group nodes; their children hang off the same parent.
                self.load_nodes(child, parent, nodes)
                continue
            data = self.read_yaml(node_file)
            parsed = self.parse(NodeFile, data, node_file) if data is not None else None
            if parsed is None:
                continue
            if parsed.id in nodes:
                self.error(
                    node_file,
                    line_of(data, ("id",)),
                    f"node id '{parsed.id}' is already used by {nodes[parsed.id].source}",
                )
                continue
            node = NodeDef(
                id=parsed.id,
                kind=parsed.kind,
                name=parsed.name or parsed.id,
                parent=parent.id,
                path=[*parent.path, parsed.id],
                repos=parsed.repos,
                groups=parsed.groups,
                settings=self.settings(data, node_file),
                source=self.rel(node_file),
                lines=_key_lines(data),
            )
            nodes[node.id] = node
            self.load_nodes(child, node, nodes)

    def load_markdown_assets(self, folder: str, require_description: bool = False) -> dict[str, AssetDef]:
        assets: dict[str, AssetDef] = {}
        directory = self.root / folder
        if not directory.is_dir():
            return assets
        for path in sorted(directory.glob("*.md")):
            name = path.stem
            text = self.read_text(path)
            if text is None:
                continue
            if not _valid_name(name):
                self.error(path, None, f"'{name}' is not a valid name (lowercase letters, digits, hyphens)")
                continue
            try:
                meta, _ = split_frontmatter(text)
            except YamlError as exc:
                self.error(path, exc.line, exc.message)
                continue
            if require_description and not meta.get("description"):
                self.error(path, 1, "frontmatter needs a description")
            assets[name] = AssetDef(
                name=name,
                description=meta.get("description"),
                content=text,
                content_hash=content_hash(text),
                source=self.rel(path),
            )
        return assets

    def load_skills(self) -> dict[str, AssetDef]:
        skills: dict[str, AssetDef] = {}
        directory = self.root / "skills"
        if not directory.is_dir():
            return skills
        for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
            skill_md = folder / "SKILL.md"
            if not skill_md.is_file():
                self.error(folder, None, "skill folder has no SKILL.md")
                continue
            text = self.read_text(skill_md)
            if text is None:
                continue
            try:
                meta, _ = split_frontmatter(text)
            except YamlError as exc:
                self.error(skill_md, exc.line, exc.message)
                continue
            if meta.get("name") != folder.name:
                self.error(skill_md, 2, f"frontmatter name must be '{folder.name}' (Agent Skills format)")
            if not meta.get("description"):
                self.error(skill_md, 2, "frontmatter needs a description (Agent Skills format)")
            if not _valid_name(folder.name):
                self.error(folder, None, f"'{folder.name}' is not a valid skill name")
                continue
            files: dict[str, str] = {}
            for extra in sorted(p for p in folder.rglob("*") if p.is_file() and p != skill_md):
                body = self.read_text(extra)
                if body is not None:
                    files[extra.relative_to(folder).as_posix()] = body
            skills[folder.name] = AssetDef(
                name=folder.name,
                description=meta.get("description"),
                content=text,
                files=files,
                content_hash=content_hash(text, files),
                source=self.rel(skill_md),
            )
        return skills

    def load_mcp(self) -> dict[str, McpDef]:
        endpoints: dict[str, McpDef] = {}
        directory = self.root / "mcp"
        if not directory.is_dir():
            return endpoints
        for path in sorted(directory.glob("*.yaml")):
            data = self.read_yaml(path)
            parsed = self.parse(McpFile, data, path) if data is not None else None
            if parsed is None:
                continue
            if parsed.name != path.stem:
                self.error(path, line_of(data, ("name",)), f"name must match the file name '{path.stem}'")
            text = path.read_text(encoding="utf-8")
            endpoints[parsed.name] = McpDef(
                **parsed.model_dump(), content_hash=content_hash(text), source=self.rel(path)
            )
        return endpoints

    def load_policies(self) -> dict[str, BundleDef]:
        bundles: dict[str, BundleDef] = {}
        directory = self.root / "policies"
        if not directory.is_dir():
            return bundles
        for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
            files: dict[str, str] = {}
            tests: dict[str, str] = {}
            for rego in sorted(folder.rglob("*.rego")):
                body = self.read_text(rego)
                if body is not None:
                    rel = rego.relative_to(folder).as_posix()
                    (tests if is_test_file(rel) else files)[rel] = body
            samples = folder / SAMPLES_FILE
            if samples.is_file():
                self.check_samples(samples)
            if not files:
                self.error(folder, None, "policy bundle has no .rego files")
                continue
            bundles[folder.name] = BundleDef(
                name=folder.name,
                files=files,
                content_hash=content_hash("", files),
                source=self.rel(folder),
                tests=tests,
            )
        return bundles

    def check_samples(self, path: Path) -> None:
        """A bundle's `samples.yaml` (TEMPA-087) in its format; the draft's test runner evaluates them."""
        text = self.read_text(path)
        if text is None:
            return
        for problem in samples_format.parse(text).problems:
            self.error(path, problem.line, f"{SAMPLES_FILE}: {problem.message}")

    def load_mcp_templates(self) -> dict[str, McpTemplate]:
        """A library pack's `mcp/<name>.yaml` templates (TEMPA-117): https URLs whose `{{placeholders}}` are
        all declared and used, on a public or placeholder host."""
        templates: dict[str, McpTemplate] = {}
        directory = self.root / "mcp"
        if not directory.is_dir():
            return templates
        for path in sorted(directory.glob("*.yaml")):
            data = self.read_yaml(path)
            parsed = self.parse(McpTemplateFile, data, path) if data is not None else None
            if parsed is None:
                continue
            if parsed.name != path.stem:
                self.error(path, line_of(data, ("name",)), f"name must match the file name '{path.stem}'")
            used = PLACEHOLDER.findall(parsed.url)
            line = line_of(data, ("url",))
            for name in used:
                if name not in parsed.placeholders:
                    self.error(path, line, f"url: placeholder {{{{{name}}}}} is not declared in placeholders")
            for name in sorted(set(parsed.placeholders) - set(used)):
                self.error(path, line_of(data, ("placeholders", name)), f"placeholder '{name}' is not used")
            problem = public_host(parsed.url)
            if problem == "no credentials in the URL":
                self.error(path, line, "url: no credentials in the URL; describe them under credential")
            elif problem is not None:
                self.error(path, line, f"url: {problem}; make it a placeholder")
            templates[parsed.name] = McpTemplate(
                **parsed.model_dump(exclude={"placeholders", "credential"}),
                placeholders=parsed.placeholders,
                credential=parsed.credential,
                source=self.rel(path),
                content_hash=content_hash(path.read_text(encoding="utf-8")),
            )
        return templates

    # --- subscribed library packs (TEMPA-118) ---------------------------------------------------------

    def load_packs(self, assets: dict[str, dict[str, Any]]) -> dict[str, PackRef]:
        """The library packs the config subscribed to: `packs/<id>/` as Tempa wrote it, checked against its
        `pack.lock` (a file changed, added or removed by hand is an error: pack files change only through a
        pack update). Their assets join `assets` under their own names; a name the config or another pack
        has already is an error."""
        directory = self.root / PACKS_DIR
        refs: dict[str, PackRef] = {}
        if not directory.is_dir():
            return refs
        for folder in sorted(directory.iterdir()):
            if not folder.is_dir():
                self.error(folder, None, "packs/ holds one folder per subscribed library pack, nothing else")
                continue
            lock = self._pack_lock(folder)
            if lock is None:
                continue
            pack = Loader(folder)
            found: dict[str, dict[str, Any]] = {
                "standards": pack.load_markdown_assets("standards"),
                "skills": pack.load_skills(),
                "commands": pack.load_markdown_assets("commands"),
                "agents": pack.load_markdown_assets("agents", require_description=True),
                "policies": pack.load_policies(),
                "mcp": {},
            }
            templates = pack.load_mcp_templates()
            prefix = self.rel(folder) + "/"
            self.issues += [Issue(prefix + i.file, i.line, i.message, i.level) for i in pack.issues]
            found["mcp"] = self._filled(folder, lock, templates)
            names: dict[str, list[str]] = {}
            for kind in PACK_KINDS:
                names[kind] = []
                for name, asset in found[kind].items():
                    if name in assets[kind]:
                        other = assets[kind][name].source
                        self.error(
                            prefix + asset.source,
                            None,
                            f"{kind}: '{name}' of pack {lock.pack} has the name of {other}; asset names are "
                            "one namespace: rename the config's own asset, or do not subscribe to both packs",
                        )
                        continue
                    assets[kind][name] = asset.model_copy(update={"source": prefix + asset.source})
                    names[kind].append(name)
            refs[lock.pack] = PackRef(
                id=lock.pack,
                version=lock.version,
                publisher=lock.publisher,
                bundle=lock.bundle,
                node=lock.node,
                assets=names,
                source=prefix + PACK_LOCK,
            )
        return refs

    def _pack_lock(self, folder: Path) -> PackLockFile | None:
        """The folder's `pack.lock` when the folder holds exactly the files it lists; else None, with
        errors."""
        lock_path = folder / PACK_LOCK
        if not lock_path.is_file():
            self.error(
                folder,
                None,
                f"no {PACK_LOCK}: files under packs/ come only from a library pack subscription (TEMPA-118)",
            )
            return None
        data = self.read_yaml(lock_path)
        lock = self.parse(PackLockFile, data, lock_path) if data is not None else None
        if lock is None:
            return None
        if lock.pack != folder.name:
            line = line_of(data, ("pack",))
            self.error(lock_path, line, f"pack must be '{folder.name}', the folder's name")
            return None
        files: dict[str, dict[str, str]] = {}
        for path in sorted(folder.rglob("*")):
            info = path.lstat()
            if path == lock_path or stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                self.error(path, None, "not a regular file; a pack has regular files only")
                continue
            files[path.relative_to(folder).as_posix()] = {
                "blob": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                "mode": "100755" if info.st_mode & 0o111 else "100644",
            }
        edited = False
        for rel in sorted(files.keys() | lock.files.keys()):
            where = f"{self.rel(folder)}/{rel}"
            if rel not in lock.files:
                message = f"not part of {lock.pack} {lock.version}"
            elif rel not in files:
                message = f"missing: part of {lock.pack} {lock.version}"
            elif files[rel]["blob"] != lock.files[rel]:
                message = "changed by hand"
            else:
                continue
            edited = True
            self.error(
                where,
                None,
                f"{message}: files under packs/ change only through a pack update (TEMPA-118); for a "
                "change of your own, add the asset outside packs/ under another name",
            )
        if edited:
            return None
        canonical = json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if "sha256:" + hashlib.sha256(canonical.encode()).hexdigest() != lock.bundle:
            self.error(
                lock_path,
                line_of(data, ("bundle",)),
                f"the files are not those of {lock.pack} {lock.version} in the library (a mode changed?)",
            )
            return None
        return lock

    def _filled(
        self, folder: Path, lock: PackLockFile, templates: dict[str, McpTemplate]
    ) -> dict[str, McpDef]:
        """A pack's MCP templates as endpoints, with the subscriber's values filled in. A template still
        missing a value is left out with a warning (a setting that names it is then an error)."""
        endpoints: dict[str, McpDef] = {}
        lock_file = f"{self.rel(folder)}/{PACK_LOCK}"
        for name, template in templates.items():
            values = lock.mcp_values.get(name, {})
            missing = sorted(set(template.placeholders) - set(values))
            if missing:
                self.issues.append(
                    Issue(
                        f"{self.rel(folder)}/{template.source}",
                        None,
                        f"MCP template '{name}' has no value for {', '.join(missing)}: it is not available "
                        "until the subscription gives one",
                        "warning",
                    )
                )
                continue
            url = fill_template(template.url, values)
            problem = public_host(url)
            if problem is not None:
                self.error(lock_file, None, f"mcp_values.{name}: {problem}")
                continue
            endpoints[name] = McpDef(
                name=name,
                description=template.description,
                url=url,
                auth=template.auth,
                tools=template.tools,
                content_hash=content_hash(template.content_hash + url),
                source=template.source,
            )
        return endpoints


def _key_lines(data: Any) -> dict[str, int]:
    """Lines of top-level keys and of each settings key, as 'id', 'repos', 'settings.skills'."""
    lines: dict[str, int] = {}
    if isinstance(data, LineDict):
        lines.update(data.key_lines)
        settings = data.get("settings")
        if isinstance(settings, LineDict):
            lines.update({f"settings.{k}": v for k, v in settings.key_lines.items()})
    return lines


def _valid_name(name: str) -> bool:
    return re.fullmatch(NAME, name) is not None
