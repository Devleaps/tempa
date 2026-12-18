// One plugin source for every harness (TEMPA-140): plugins/core (the launcher, the install-cli wrapper and the
// Agent Plugins 1.0 manifest and MCP declaration) plus plugins/overlays/<harness> (what only that harness reads),
// assembled into dist/plugins/<harness>/ and checked against plugins/schema and the capability matrix.
// See docs/harnesses.md#plugin-packaging.
import { createHash } from "node:crypto";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { dirname, join, relative, sep } from "node:path";

import type { Capability, HarnessDescriptor, HarnessId, Support } from "../src/harness/adapter.js";
import { ANTIGRAVITY, CLAUDE_CODE, CODEX, COPILOT, GEMINI_CLI } from "../src/harness/matrices.js";
import { validateJson } from "./json-schema.js";
import type { JsonSchema } from "./json-schema.js";
import { NOTICES } from "./notices.js";

/** What a plugin can carry, each tied to the capability that decides whether the harness gets it. */
export type Surface = "hooks" | "mcp" | "commands" | "subagents" | "skills";

/**
 * A manifest the build writes from the core's plugin.json plus the overlay's `<name>.overlay.json`: the Agent
 * Plugins `plugin.json`, Codex's own `.codex-plugin/plugin.json` or Gemini's `gemini-extension.json`.
 */
export type GeneratedManifest = "plugin.json" | ".codex-plugin/plugin.json" | "gemini-extension.json";

export interface PluginSpec {
  harness: HarnessId;
  /** Core paths (relative to plugins/core) the plugin carries; a `dir/` that does not exist is skipped. */
  core: string[];
  manifest?: GeneratedManifest;
  /** Schema (in plugins/schema) for each JSON file of the assembled plugin. */
  schemas: Record<string, string>;
  /** Where the harness reads each surface: a file, a directory (`dir/`) or a key of a JSON file (`file#key`). */
  surfaces: Partial<Record<Surface, string>>;
  /** The branch the release workflow commits this plugin to; its marketplace entry installs from there. */
  releaseBranch: string;
  /** Released to `releaseBranch` by release-cli.yml. The others are CI artifacts until their epics ship. */
  released: boolean;
  /**
   * Set (with the reason) when the CLI writes the MCP server into the harness's own config instead, so the plugin
   * must not declare a second one.
   */
  mcpFromCli?: string;
  /** Paths the plugin must not carry, with the reason. */
  forbidden?: Record<string, string>;
  /** The plugin's own repository, which the release fills with the built plugin (TEMPA-171). */
  repo?: PluginRepo;
}

/**
 * A repository that holds one built plugin at its root, plus the files of `plugins/repos/<harness>/`: its own
 * marketplace (named `devleaps`, so the plugin stays `tempa@devleaps`) and the README. release-cli.yml pushes it
 * as one new commit on `main`, in a history of its own: nothing of this repository's history reaches it.
 */
export interface PluginRepo {
  /** `owner/name` on GitHub. */
  name: string;
  /**
   * The marketplace file the harness reads in that repository. None where the harness installs the repository
   * root itself (Gemini CLI, Antigravity): the plugin's manifest is at the root then.
   */
  marketplace?: string;
  /** Schema (in plugins/schema) for the marketplace file, where there is one. */
  marketplaceSchema?: string;
}

/** The marketplace name every Tempa plugin is installed from: `tempa@devleaps`. */
export const MARKETPLACE = "devleaps";

/**
 * Files every plugin repository must carry, next to its marketplace (TEMPA-110): the third-party notices come with
 * the bundled CLI, so a tree without them would breach the bundled packages' licences.
 */
export const REPO_FILES = ["README.md", "LICENSE", "SECURITY.md", NOTICES];

/**
 * The only Markdown a plugin repository may carry: its README, security policy and third-party notices, and the
 * plugin's own commands and skills. Anything else (docs/, a backlog, a CLAUDE.md) would be an internal document
 * leaking out (TEMPA-110).
 */
const REPO_MARKDOWN =
  /^(README\.md|SECURITY\.md|THIRD_PARTY_NOTICES\.md|commands\/[\w-]+\.md|skills\/[\w-]+\/SKILL\.md)$/;

/** The shell launcher, its Windows twin (TEMPA-115: tempa-launch.cmd runs tempa-launch.ps1) and install-cli's wrapper. */
const LAUNCHER = ["bin/tempa-launch", "bin/tempa-launch.cmd", "bin/tempa-launch.ps1", "scripts/tempa"];

/**
 * The Node launcher (TEMPA-151, shared since TEMPA-177): for harnesses that run one hook command line on every OS,
 * it hands over to tempa-launch or tempa-launch.ps1 and fails closed in the harness's own way.
 */
const NODE_LAUNCHER = "bin/tempa-launch.mjs";

export const PLUGIN_SPECS: Record<HarnessId, PluginSpec> = {
  "claude-code": {
    harness: "claude-code",
    // Claude Code reads .claude-plugin/plugin.json and .mcp.json from the overlay, not the Agent Plugins files.
    // scripts/tempa.cmd: install-cli's wrapper for PowerShell and cmd on Windows (only this plugin has install-cli).
    core: [...LAUNCHER, "scripts/tempa.cmd"],
    schemas: {
      ".claude-plugin/plugin.json": "claude-code-plugin.schema.json",
      ".mcp.json": "claude-code-mcp.schema.json",
      "hooks/hooks.json": "claude-code-hooks.schema.json",
    },
    surfaces: {
      hooks: "hooks/hooks.json",
      mcp: ".mcp.json",
      commands: "commands/",
      subagents: "agents/",
      skills: "skills/",
    },
    releaseBranch: "plugin-release",
    released: true,
    repo: { name: "Devleaps/tempa-claude-code", marketplace: ".claude-plugin/marketplace.json" },
  },
  codex: {
    harness: "codex",
    // Its skills/ holds the onboarding skill. No mcp.json: see mcpFromCli.
    core: [...LAUNCHER, "skills/"],
    // Codex's own manifest, not the Agent Plugins plugin.json: Codex 0.157 loads no hooks from a plugin whose
    // manifest is the root plugin.json (TEMPA-149, codex-rs/core-plugins/src/loader.rs).
    manifest: ".codex-plugin/plugin.json",
    schemas: {
      ".codex-plugin/plugin.json": "codex-plugin.schema.json",
      "hooks/hooks.json": "codex-hooks.schema.json",
    },
    surfaces: { hooks: "hooks/hooks.json", mcp: "mcp.json", commands: "commands/", skills: "skills/" },
    // Installed from .agents/plugins/marketplace.json (TEMPA-141).
    releaseBranch: "plugin-release-codex",
    released: true,
    repo: {
      name: "Devleaps/tempa-codex",
      marketplace: ".agents/plugins/marketplace.json",
      marketplaceSchema: "codex-marketplace.schema.json",
    },
    mcpFromCli:
      "the IDE extension loads no plugins, so the CLI writes [mcp_servers.tempa] into ~/.codex/config.toml (TEMPA-146)",
    forbidden: {
      "plugin.json":
        "Codex reads a root plugin.json first, as an Agent Plugins manifest, and then runs none of its hooks",
    },
  },
  copilot: {
    harness: "copilot",
    // The overlay's own mcp.json starts the proxy with `--harness copilot` (TEMPA-164).
    core: [...LAUNCHER, "skills/"],
    manifest: "plugin.json",
    schemas: {
      "plugin.json": "agent-plugin.schema.json",
      "mcp.json": "agent-plugin-mcp.schema.json",
      "com.github.copilot/hooks/hooks.json": "copilot-hooks.schema.json",
    },
    surfaces: {
      hooks: "com.github.copilot/hooks/hooks.json",
      mcp: "mcp.json",
      commands: "com.github.copilot/commands/",
      subagents: "com.github.copilot/agents/",
      skills: "skills/",
    },
    // Installed from .github/plugin/marketplace.json, which Copilot reads before .claude-plugin/ (TEMPA-159),
    // and released since the hook adapter exists (TEMPA-160).
    releaseBranch: "plugin-release-copilot",
    released: true,
    repo: {
      name: "Devleaps/tempa-copilot",
      marketplace: ".github/plugin/marketplace.json",
      marketplaceSchema: "copilot-marketplace.schema.json",
    },
  },
  "gemini-cli": {
    harness: "gemini-cli",
    core: [...LAUNCHER, NODE_LAUNCHER, "skills/"],
    manifest: "gemini-extension.json",
    schemas: {
      "gemini-extension.json": "gemini-extension.schema.json",
      "hooks/hooks.json": "gemini-hooks.schema.json",
    },
    surfaces: {
      hooks: "hooks/hooks.json",
      mcp: "gemini-extension.json#mcpServers",
      commands: "commands/",
      subagents: "agents/",
      skills: "skills/",
    },
    // Installed with `gemini extensions install https://github.com/Devleaps/tempa-gemini-cli`; Gemini has no
    // marketplace file to read. The release branch still gets every release, for installs made from it (TEMPA-151).
    releaseBranch: "plugin-release-gemini-cli",
    released: true,
    repo: { name: "Devleaps/tempa-gemini-cli" },
  },
  antigravity: {
    harness: "antigravity",
    core: [...LAUNCHER, NODE_LAUNCHER, "skills/"],
    // Antigravity's own plugin.json schema, the root hooks.json (hooks/hooks.json is not read) and mcp_config.json.
    manifest: "plugin.json",
    schemas: {
      "plugin.json": "antigravity-plugin.schema.json",
      "mcp_config.json": "antigravity-mcp.schema.json",
      "hooks.json": "antigravity-hooks.schema.json",
    },
    surfaces: {
      hooks: "hooks.json",
      mcp: "mcp_config.json#mcpServers",
      commands: "commands/",
      subagents: "agents/",
      skills: "skills/",
    },
    // Installed with `agy plugin install https://github.com/Devleaps/tempa-antigravity`, and released since the hook
    // adapter makes the harness supported (TEMPA-178). The release branch still gets every release, for installs
    // made from it (TEMPA-177).
    releaseBranch: "plugin-release-antigravity",
    released: true,
    repo: { name: "Devleaps/tempa-antigravity" },
  },
};

/** `<harness> <branch>` per released plugin: what release-cli.yml commits where. */
export function releases(): string[] {
  return Object.values(PLUGIN_SPECS)
    .filter((spec) => spec.released)
    .map((spec) => `${spec.harness} ${spec.releaseBranch}`);
}

/** `<harness> <owner/name>` per released plugin with its own repository: what release-cli.yml pushes where. */
export function pluginRepos(): string[] {
  return Object.values(PLUGIN_SPECS).flatMap((spec) =>
    spec.released && spec.repo ? [`${spec.harness} ${spec.repo.name}`] : [],
  );
}

export const DESCRIPTORS: Record<HarnessId, HarnessDescriptor> = {
  "claude-code": CLAUDE_CODE,
  codex: CODEX,
  copilot: COPILOT,
  "gemini-cli": GEMINI_CLI,
  antigravity: ANTIGRAVITY,
};

export interface PluginFile {
  content: Buffer;
  mode: 0o644 | 0o755;
}

/** The assembled plugin: relative path (with `/`) to file, sorted by path. */
export type PluginFiles = Map<string, PluginFile>;

export interface AssembleOptions {
  repoRoot: string;
  /** The CLI's version (client/package.json), stamped into generated manifests. */
  version: string;
  /**
   * The bundled CLI (client/dist/tempa.js), shipped as bin/tempa.mjs, with the THIRD_PARTY_NOTICES.md that
   * client/build.mjs writes next to it, shipped at the plugin root.
   */
  cli?: string;
}

/** Core plus overlay plus generated manifests plus the bundled CLI. Throws when the overlay shadows the core. */
export function assemblePlugin(spec: PluginSpec, options: AssembleOptions): PluginFiles {
  const coreDir = join(options.repoRoot, "plugins/core");
  const overlayDir = join(options.repoRoot, "plugins/overlays", spec.harness);
  const files: PluginFiles = new Map();
  for (const path of spec.core) {
    const full = join(coreDir, path);
    if (path.endsWith("/") && !existsSync(full)) continue; // an optional directory, such as skills/
    for (const file of walk(full))
      files.set(relative(coreDir, file).split(sep).join("/"), readPluginFile(file));
  }
  for (const file of walk(overlayDir)) {
    const path = relative(overlayDir, file).split(sep).join("/");
    if (path.endsWith(".overlay.json")) continue;
    if (files.has(path))
      throw new Error(`plugins/overlays/${spec.harness}/${path} shadows plugins/core/${path}`);
    files.set(path, readPluginFile(file));
  }
  if (spec.manifest) {
    const manifest = generateManifest(spec.manifest, coreDir, overlayDir, options.version);
    files.set(spec.manifest, { content: Buffer.from(`${JSON.stringify(manifest, null, 2)}\n`), mode: 0o644 });
  }
  if (options.cli) {
    files.set("bin/tempa.mjs", { content: readFileSync(options.cli), mode: 0o755 });
    const notices = join(dirname(options.cli), NOTICES);
    if (!existsSync(notices))
      throw new Error(`${notices} does not exist: build the CLI with client/build.mjs, which writes it`);
    files.set(NOTICES, readPluginFile(notices));
  }
  return new Map([...files].sort(([a], [b]) => (a < b ? -1 : 1)));
}

/**
 * The plugin plus `plugins/repos/<harness>/`: the tree of its own repository, with every text file made public
 * (`publicText`). Throws when a file shadows one.
 */
export function assembleRepo(spec: PluginSpec, options: AssembleOptions): PluginFiles {
  const files = assemblePlugin(spec, options);
  const repoDir = join(options.repoRoot, "plugins/repos", spec.harness);
  for (const file of walk(repoDir)) {
    const path = relative(repoDir, file).split(sep).join("/");
    if (files.has(path))
      throw new Error(`plugins/repos/${spec.harness}/${path} shadows the plugin's ${path}`);
    files.set(path, readPluginFile(file));
  }
  for (const [path, file] of files) {
    if (file.content.includes(0)) continue; // binary
    const text = file.content.toString("utf8");
    const scrubbed = publicText(text);
    if (scrubbed !== text) files.set(path, { ...file, content: Buffer.from(scrubbed) });
  }
  return new Map([...files].sort(([a], [b]) => (a < b ? -1 : 1)));
}

/** Where the public docs live, and the pages served there (web/src/lib/docs.ts). */
export const PUBLIC_DOCS_URL = "https://tempa.devleaps.nl/docs";
const PUBLIC_DOC_PAGES = new Set([
  "install",
  "cli",
  "accounts",
  "config",
  "profiles",
  "library",
  "policies",
  "hooks",
  "mcp-proxy",
  "mcp-server",
  "mcp-clients",
]);

const STORY_ID = String.raw`TEMPA-\d{3}[a-z]?`;
/** A path into the monorepo's docs (`docs/hooks.md#x`), not part of a URL or a longer path. */
const PRIVATE_DOC = /(?<![\w./-])docs\/([\w/-]+)\.md\b(#[\w-]+)?/g;
/** What a public repository may not carry: a story id or a path into the monorepo's docs. */
export const PRIVATE_REFERENCE = new RegExp(`${STORY_ID}|(?<![\\w./-])docs/[\\w/-]+\\.md\\b`);

/**
 * A published file's text without references a reader of the public repository cannot follow (TEMPA-240): story
 * ids are dropped, and `docs/<page>.md` links become the public docs (the page when it is published there).
 */
export function publicText(text: string): string {
  return text
    .replace(PRIVATE_DOC, (_, page: string, anchor: string | undefined) =>
      PUBLIC_DOC_PAGES.has(page) ? `${PUBLIC_DOCS_URL}/${page}${anchor ?? ""}` : PUBLIC_DOCS_URL,
    )
    .replace(new RegExp(` ?\\(${STORY_ID}\\)`, "g"), "")
    .replace(new RegExp(`\\(${STORY_ID}[,;:] ?`, "g"), "(")
    .replace(new RegExp(`[,;]? ?${STORY_ID}(?=[),;.])`, "g"), "")
    .replace(new RegExp(`${STORY_ID}[,;:]? ?`, "g"), "");
}

/**
 * Every problem with a plugin repository's tree; empty when it may be pushed. Its marketplace is `devleaps` with
 * one plugin, `tempa`, installed from the repository root, so the plugin stays `tempa@devleaps`. Without a
 * marketplace the harness installs the root itself, so the plugin's manifest must be there.
 */
export function checkRepo(spec: PluginSpec, files: PluginFiles, schemas: Map<string, JsonSchema>): string[] {
  const repo = spec.repo;
  if (!repo) return [];
  const errors = REPO_FILES.filter((path) => !files.has(path)).map((path) => `${path}: missing`);
  for (const [path, file] of files) {
    if ((path.endsWith(".md") && !REPO_MARKDOWN.test(path)) || path.startsWith("docs/"))
      errors.push(`${path}: not for a public repository (only the README, SECURITY.md, commands and skills)`);
    const found = file.content.includes(0) ? null : PRIVATE_REFERENCE.exec(file.content.toString("utf8"));
    if (found)
      errors.push(`${path}: refers to ${found[0]}, which a reader of the public repository cannot follow`);
  }
  if (!repo.marketplace) {
    if (!spec.manifest || !files.has(spec.manifest))
      errors.push(
        `${spec.manifest ?? "the manifest"}: missing at the repository root, which the harness installs`,
      );
    return errors;
  }
  const file = files.get(repo.marketplace);
  const market = file ? parseJson(file.content) : undefined;
  if (!isPlainObject(market)) return [...errors, `${repo.marketplace}: missing or not a JSON object`];
  if (repo.marketplaceSchema) {
    const schema = schemas.get(repo.marketplaceSchema);
    if (!schema) throw new Error(`plugins/schema/${repo.marketplaceSchema} does not exist`);
    errors.push(...validateJson(market, schema).map((e) => `${repo.marketplace}: ${e}`));
  }
  if (market.name !== MARKETPLACE)
    errors.push(`${repo.marketplace}: name is ${String(market.name)}, not ${MARKETPLACE}`);
  const plugins = Array.isArray(market.plugins) ? market.plugins : [];
  const only = plugins.length === 1 && isPlainObject(plugins[0]) ? plugins[0] : undefined;
  if (only?.name !== "tempa" || only.source !== "./")
    errors.push(`${repo.marketplace}: must list one plugin, tempa, with source "./" (the repository root)`);
  return errors;
}

function generateManifest(name: GeneratedManifest, coreDir: string, overlayDir: string, version: string) {
  const core = readJson(join(coreDir, "plugin.json")) as Record<string, unknown>;
  const overlayPath = join(overlayDir, name.replace(/\.json$/, ".overlay.json"));
  const overlay = existsSync(overlayPath) ? (readJson(overlayPath) as Record<string, unknown>) : {};
  const { $schema, name: pluginName, ...rest } = core;
  const bases: Record<GeneratedManifest, Record<string, unknown>> = {
    "plugin.json": { $schema, name: pluginName, version, ...rest },
    // The same fields without the Agent Plugins $schema, which would make Codex read it as one.
    ".codex-plugin/plugin.json": { name: pluginName, version, ...rest },
    "gemini-extension.json": { name: pluginName, version, description: core.description },
  };
  return merge(bases[name], overlay);
}

function merge(base: Record<string, unknown>, overlay: Record<string, unknown>): Record<string, unknown> {
  const out = { ...base };
  for (const [key, value] of Object.entries(overlay)) {
    const current = out[key];
    out[key] = isPlainObject(current) && isPlainObject(value) ? merge(current, value) : value;
  }
  return out;
}

export interface CheckOptions {
  descriptor: HarnessDescriptor;
  version: string;
  schemas: Map<string, JsonSchema>;
}

/** Every problem with an assembled plugin; empty when it may ship. */
export function checkPlugin(spec: PluginSpec, files: PluginFiles, options: CheckOptions): string[] {
  const errors: string[] = [];
  for (const [path, schemaName] of Object.entries(spec.schemas)) {
    const file = files.get(path);
    if (!file) {
      if (!isSurfaceFile(spec, path)) errors.push(`${path}: missing`);
      continue;
    }
    const value = parseJson(file.content);
    if (value === undefined) {
      errors.push(`${path}: not valid JSON`);
      continue;
    }
    const schema = options.schemas.get(schemaName);
    if (!schema) throw new Error(`plugins/schema/${schemaName} does not exist`);
    errors.push(
      ...validateJson(value, schema, (ref) => options.schemas.get(ref)).map((e) => `${path}: ${e}`),
    );
    errors.push(...checkIdentity(path, value, options.version));
    errors.push(...checkPaths(path, value, files));
  }
  for (const [path, reason] of Object.entries(spec.forbidden ?? {}))
    if (files.has(path)) errors.push(`${path}: must not be in the plugin (${reason})`);
  errors.push(...checkSurfaces(spec, files, options.descriptor));
  if (spec.surfaces.hooks && files.has(spec.surfaces.hooks)) {
    errors.push(...checkHookHarness(spec.surfaces.hooks, files, spec.harness));
  }
  // A surface may name a key in a file (`mcp_config.json#mcpServers`): the file is what is checked.
  const mcpFile = spec.surfaces.mcp?.split("#")[0];
  if (mcpFile && files.has(mcpFile)) {
    errors.push(...checkMcpHarness(mcpFile, files, spec.harness));
  }
  if (files.get("bin/tempa-launch")?.mode !== 0o755)
    errors.push("bin/tempa-launch: missing or not executable");
  return errors;
}

/** A manifest's name is tempa and its version the CLI's (a hooks file's numeric `version` is its format). */
function checkIdentity(path: string, value: unknown, version: string): string[] {
  if (!isPlainObject(value)) return [];
  const errors: string[] = [];
  if (typeof value.version === "string" && value.version !== version) {
    errors.push(`${path}: version is ${value.version}, the CLI is ${version}`);
  }
  if (typeof value.name === "string" && value.name !== "tempa")
    errors.push(`${path}: name is ${value.name}, not tempa`);
  return errors;
}

/** Every `./` path a manifest names (MCP command, hooks file) is in the plugin. */
function checkPaths(path: string, value: unknown, files: PluginFiles): string[] {
  return strings(value)
    .filter((s) => /^\.\/[^\s]+$/.test(s))
    .map((s) => s.slice(2))
    .filter((p) => !files.has(p) && ![...files.keys()].some((f) => f.startsWith(`${p.replace(/\/$/, "")}/`)))
    .map((p) => `${path}: ./${p} is not in the plugin`);
}

const SURFACE_CAPABILITY: Record<Surface, Capability> = {
  hooks: "deny",
  mcp: "mcp_proxy",
  commands: "commands",
  subagents: "subagents",
  skills: "skills",
};

/**
 * The plugin carries a surface only where the capability matrix says the harness supports it: hooks where it
 * can deny at all (ask degrades inside the hook), the MCP proxy unless it is `none`, and commands, subagents
 * and skills only when `native` (a degraded one, such as commands-as-skills, is rendered differently).
 * Hooks and the MCP proxy are the guardrail and the shared context, so a harness that supports them must get them.
 */
function checkSurfaces(spec: PluginSpec, files: PluginFiles, descriptor: HarnessDescriptor): string[] {
  const errors: string[] = [];
  for (const surface of Object.keys(SURFACE_CAPABILITY) as Surface[]) {
    const capability = SURFACE_CAPABILITY[surface];
    const support = descriptor.capabilities[capability];
    const where = spec.surfaces[surface];
    const fromCli = surface === "mcp" && spec.mcpFromCli !== undefined;
    const guardrail = (surface === "hooks" || surface === "mcp") && !fromCli;
    const allowed = fromCli ? false : guardrail ? support.level !== "none" : support.level === "native";
    const shipped = where !== undefined && hasSurface(files, where);
    if (shipped && fromCli) {
      errors.push(`${where}: the CLI writes ${descriptor.name}'s MCP server (${spec.mcpFromCli})`);
    } else if (shipped && !allowed) {
      errors.push(
        `${where}: ${descriptor.name}'s ${capability} is ${describe(support)}, so the plugin must not ship ${surface}`,
      );
    }
    if (guardrail && allowed && !shipped) {
      errors.push(
        `${where ?? surface}: ${descriptor.name} supports ${capability}, so the plugin must ship ${surface}`,
      );
    }
  }
  return errors;
}

function describe(support: Support): string {
  return support.level === "degraded" ? `degraded (${support.rule})` : support.level;
}

function hasSurface(files: PluginFiles, where: string): boolean {
  const [file, key] = where.split("#") as [string, string | undefined];
  if (file.endsWith("/")) return [...files.keys()].some((f) => f.startsWith(file));
  const content = files.get(file)?.content;
  if (!content) return false;
  if (!key) return true;
  const value = parseJson(content);
  return isPlainObject(value) && isPlainObject(value[key]) && Object.keys(value[key]).length > 0;
}

function isSurfaceFile(spec: PluginSpec, path: string): boolean {
  return Object.values(spec.surfaces).includes(path);
}

/**
 * Every hook calls the launcher with this plugin's own `--harness`: in exec form (`command` plus `args`), or in
 * each command line it has (Copilot's `bash` for the CLI, `powershell` for the CLI on Windows and `command` for
 * VS Code, and Codex's `commandWindows`, are checked separately).
 */
function checkHookHarness(path: string, files: PluginFiles, harness: HarnessId): string[] {
  const value = parseJson(files.get(path)?.content ?? Buffer.from(""));
  const found = new Set<string>();
  const visit = (node: unknown): void => {
    if (Array.isArray(node)) node.forEach(visit);
    if (!isPlainObject(node)) return;
    if (node.type === "command") {
      for (const line of commandLines(node)) {
        const match = /tempa-launch.*--harness[ "]+([a-z-]+)/.exec(line);
        found.add(match?.[1] ?? "none");
      }
    }
    Object.values(node).forEach(visit);
  };
  visit(value);
  const wrong = [...found].filter((h) => h !== harness);
  if (found.size > 0 && wrong.length === 0) return [];
  return [
    `${path}: hooks must call tempa-launch with --harness ${harness}, found ${wrong.join(", ") || "none"}`,
  ];
}

/**
 * A `tempa mcp` names this plugin's harness (`--harness <id>`, TEMPA-164), so the control plane hands out the right
 * profile. Without `--harness` the proxy takes Claude Code's: right for its plugin only (TEMPA-181).
 */
function checkMcpHarness(path: string, files: PluginFiles, harness: HarnessId): string[] {
  const value = parseJson(files.get(path)?.content ?? Buffer.from(""));
  const servers = isPlainObject(value) && isPlainObject(value.mcpServers) ? value.mcpServers : {};
  const tempa = servers.tempa;
  const args = isPlainObject(tempa) && Array.isArray(tempa.args) ? tempa.args.map(String) : [];
  const at = args.indexOf("--harness");
  const named = at === -1 ? (harness === "claude-code" ? harness : "none") : (args[at + 1] ?? "none");
  if (named === harness) return [];
  return [`${path}: the tempa MCP server must run with --harness ${harness}, found ${named}`];
}

function commandLines(handler: Record<string, unknown>): string[] {
  if (Array.isArray(handler.args)) return [[handler.command, ...handler.args].join(" ")];
  // Windows forms too (TEMPA-115): Copilot's `powershell`, Codex's `commandWindows`.
  const lines = [handler.command, handler.bash, handler.powershell, handler.commandWindows].filter(
    (l): l is string => typeof l === "string",
  );
  return lines.length > 0 ? lines : [""];
}

export interface BuildOptions {
  repoRoot: string;
  /** Output directory; each plugin goes to <out>/<harness>, replacing what was there. */
  out: string;
  version: string;
  cli?: string;
  harnesses?: HarnessId[];
  /** Also write each plugin repository's tree to <reposOut>/<harness> (TEMPA-171). */
  reposOut?: string;
}

export interface BuildResult {
  harness: HarnessId;
  dir: string;
  files: PluginFiles;
  errors: string[];
  released: boolean;
  releaseBranch: string;
  /** The plugin repository's tree, when `reposOut` was given and the plugin has one. */
  repo?: { name: string; dir: string; files: PluginFiles };
}

/** Assemble, check and write every (or each requested) harness's plugin. Writes even a plugin with errors. */
export function buildPlugins(options: BuildOptions): BuildResult[] {
  const schemas = loadSchemas(options.repoRoot);
  const harnesses = options.harnesses ?? (Object.keys(PLUGIN_SPECS) as HarnessId[]);
  return harnesses.map((harness) => {
    const spec = PLUGIN_SPECS[harness];
    const files = assemblePlugin(spec, options);
    const errors = checkPlugin(spec, files, {
      descriptor: DESCRIPTORS[harness],
      version: options.version,
      schemas,
    });
    const dir = join(options.out, harness);
    writePlugin(dir, files);
    const result: BuildResult = {
      harness,
      dir,
      files,
      errors,
      released: spec.released,
      releaseBranch: spec.releaseBranch,
    };
    if (options.reposOut && spec.repo) {
      const repoFiles = assembleRepo(spec, options);
      errors.push(...checkRepo(spec, repoFiles, schemas).map((e) => `repo ${spec.repo?.name}: ${e}`));
      const repoDir = join(options.reposOut, harness);
      writePlugin(repoDir, repoFiles);
      result.repo = { name: spec.repo.name, dir: repoDir, files: repoFiles };
    }
    return result;
  });
}

export function writePlugin(dir: string, files: PluginFiles): void {
  rmSync(dir, { recursive: true, force: true });
  for (const [path, file] of files) {
    const target = join(dir, path);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, file.content);
    chmodSync(target, file.mode);
  }
}

export function loadSchemas(repoRoot: string): Map<string, JsonSchema> {
  const dir = join(repoRoot, "plugins/schema");
  return new Map(
    readdirSync(dir)
      .filter((f) => f.endsWith(".schema.json"))
      .map((f) => [f, readJson(join(dir, f)) as JsonSchema]),
  );
}

/** `<mode> <git blob hash> <path>` per file: `git ls-tree -r` of a branch that holds the plugin. */
export function listing(files: PluginFiles): string[] {
  return [...files].map(([path, file]) => `100${file.mode.toString(8)} ${gitBlobHash(file.content)} ${path}`);
}

export function gitBlobHash(content: Buffer): string {
  return createHash("sha1").update(`blob ${content.length}\0`).update(content).digest("hex");
}

function walk(path: string): string[] {
  if (!existsSync(path)) throw new Error(`${path} does not exist`);
  if (!statSync(path).isDirectory()) return [path];
  return readdirSync(path)
    .filter((name) => name !== ".DS_Store")
    .flatMap((name) => walk(join(path, name)));
}

function readPluginFile(path: string): PluginFile {
  const content = readFileSync(path);
  // Windows has no executable bit (TEMPA-115): there a script is executable when it starts with a shebang, as
  // bin/tempa-launch and scripts/tempa do, so the plugin is the same from every checkout.
  const executable =
    process.platform === "win32" ? content.subarray(0, 2).toString() === "#!" : statSync(path).mode & 0o111;
  return { content, mode: executable ? 0o755 : 0o644 };
}

function readJson(path: string): unknown {
  return JSON.parse(readFileSync(path, "utf8"));
}

function parseJson(content: Buffer): unknown {
  try {
    return JSON.parse(content.toString("utf8"));
  } catch {
    return undefined;
  }
}

function strings(value: unknown): string[] {
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) return value.flatMap(strings);
  if (isPlainObject(value)) return Object.values(value).flatMap(strings);
  return [];
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
