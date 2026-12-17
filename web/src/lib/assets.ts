/**
 * Pure helpers for the asset editors on a draft (TEMPA-086): grouping the assets per kind, who uses them,
 * the frontmatter as a small form, the MCP endpoint form, and the "add to node" shortcut as the tree
 * operation `set_setting` (TEMPA-085).
 */
import type {
  AssetKind,
  AssetKindInfo,
  AssetReference,
  AssetSummary,
  DraftTreeNode,
  McpEndpointForm,
  SettingSpec,
  TreeOperation,
} from "./api-types";

/** Asset names, as tempa_config's NAME: lowercase letters, digits and hyphens, at most 64. */
export function validAssetName(name: string): boolean {
  return name.length <= 64 && /^[a-z0-9][a-z0-9-]*$/.test(name);
}

export function byKind(
  kinds: AssetKindInfo[],
  assets: AssetSummary[],
): { info: AssetKindInfo; assets: AssetSummary[] }[] {
  return kinds.map((info) => ({ info, assets: assets.filter((a) => a.kind === info.kind) }));
}

/** "devleaps adds it, team-platform removes it", or null when no node names it. */
export function usedByText(refs: AssetReference[]): string | null {
  if (!refs.length) return null;
  return refs.map((r) => `${r.node} ${r.list === "add" ? "adds" : "removes"} it`).join(", ");
}

export interface FrontmatterForm {
  description: string;
  /** Other text fields, editable. */
  fields: { key: string; value: string }[];
  /** Fields that are not text (lists, numbers): kept as they are; edit them in the Files tab. */
  kept: Record<string, unknown>;
}

/** The kinds a standards owner writes (config.edit_content, TEMPA-280); not an MCP endpoint. */
export const CONTENT_KINDS: readonly AssetKind[] = ["standard", "skill", "command", "agent"];

export interface AssetActions {
  /** Change the asset's content (and make new ones of its kind). */
  edit: boolean;
  /** "Add to a node": a node's setting, the tree's. */
  addToNode: boolean;
  /** Rename and delete; with a node naming it, these rewrite that node's setting too. */
  renameDelete: boolean;
}

/**
 * What the Assets tab offers on an asset of `kind` that `usedBy` nodes name, for a viewer who may change
 * everything (config.edit) or only the content kinds (config.edit_content, TEMPA-280: never a node's
 * settings, so no "Add to a node" and no rename or delete while a node names it). The API refuses the rest.
 */
export function assetActions(kind: AssetKind, usedBy: number, contentOnly: boolean): AssetActions {
  if (!contentOnly) return { edit: true, addToNode: true, renameDelete: true };
  const edit = CONTENT_KINDS.includes(kind);
  return { edit, addToNode: false, renameDelete: edit && usedBy === 0 };
}

/** Kinds whose frontmatter name is the asset's own, set by tempa-api (Agent Skills; subagents). */
export const NAMED_KINDS: readonly AssetKind[] = ["skill", "agent"];

export function frontmatterForm(
  kind: AssetKind,
  meta: Record<string, unknown> | null | undefined,
): FrontmatterForm {
  const form: FrontmatterForm = { description: "", fields: [], kept: {} };
  for (const [key, value] of Object.entries(meta ?? {})) {
    if (key === "name" && NAMED_KINDS.includes(kind)) continue;
    if (key === "description" && typeof value === "string") form.description = value;
    else if (typeof value === "string") form.fields.push({ key, value });
    else form.kept[key] = value;
  }
  return form;
}

/** The frontmatter to send: every field (it replaces the old ones), without empty ones. A skill's or
 * subagent's name is left to tempa-api. */
export function frontmatterOf(form: FrontmatterForm): Record<string, unknown> {
  const meta: Record<string, unknown> = {};
  if (form.description.trim()) meta.description = form.description.trim();
  for (const { key, value } of form.fields) {
    if (key.trim() && key.trim() !== "description") meta[key.trim()] = value;
  }
  return { ...meta, ...form.kept };
}

/** What is wrong with the form before it is sent, or null. */
export function frontmatterProblem(info: AssetKindInfo, form: FrontmatterForm): string | null {
  if (info.required.includes("description") && !form.description.trim()) {
    return `A ${info.label} needs a description.`;
  }
  const keys = form.fields.map((f) => f.key.trim()).filter(Boolean);
  if (new Set(keys).size !== keys.length) return "A frontmatter field appears twice.";
  return null;
}

export interface EndpointForm {
  url: string;
  auth: McpEndpointForm["auth"];
  /** per-user only (TEMPA-283): the OAuth scope; empty: read. */
  scope: string;
  everyTool: boolean;
  /** One tool per line. */
  tools: string;
  description: string;
}

export function endpointForm(endpoint: McpEndpointForm | null | undefined): EndpointForm {
  return {
    url: endpoint?.url ?? "",
    auth: endpoint?.auth ?? "tempa-device",
    scope: endpoint?.scope ?? "",
    everyTool: endpoint?.tools == null,
    tools: (endpoint?.tools ?? []).join("\n"),
    description: endpoint?.description ?? "",
  };
}

export function endpointOf(form: EndpointForm): McpEndpointForm {
  const tools = [
    ...new Set(
      form.tools
        .split("\n")
        .map((t) => t.trim())
        .filter(Boolean),
    ),
  ];
  const scope = form.auth === "per-user" ? form.scope.trim().split(/\s+/).filter(Boolean).join(" ") : "";
  return {
    url: form.url.trim(),
    auth: form.auth,
    ...(scope ? { scope } : {}),
    tools: form.everyTool ? null : tools,
    description: form.description.trim() || null,
  };
}

export function endpointProblem(form: EndpointForm): string | null {
  if (!/^https?:\/\/\S+$/.test(form.url.trim()))
    return "The URL starts with https:// (or http:// for a local server).";
  if (form.auth === "per-user" && !form.url.trim().startsWith("https://"))
    return "An MCP server people sign in to themselves needs an https:// URL.";
  return null;
}

/**
 * The shortcut "add to node": the asset kind's list setting on the node with the asset added (and no longer
 * removed), keeping the node's mode, or the catalogue's default mode when the node does not set it yet.
 */
export function addToNodeOperation(node: DraftTreeNode, spec: SettingSpec, name: string): TreeOperation {
  const own = node.settings[spec.key];
  const add = [...new Set([...(own?.add ?? []), name])];
  const remove = (own?.remove ?? []).filter((r) => r !== name);
  return {
    op: "set_setting",
    node: node.id,
    key: spec.key,
    mode: own?.mode ?? spec.default_mode,
    add,
    ...(remove.length ? { remove } : {}),
  };
}

/** The nodes that do not add the asset yet: where "add to node" can go. */
export function nodesWithout(nodes: DraftTreeNode[], setting: string, name: string): DraftTreeNode[] {
  return nodes.filter((n) => !(n.settings[setting]?.add ?? []).includes(name));
}

/** A new file of a skill: a relative path in its folder, not SKILL.md. */
export function skillFileProblem(path: string, existing: string[]): string | null {
  const segments = path.split("/");
  if (
    !path ||
    path.startsWith("/") ||
    path.includes("\\") ||
    segments.some((s) => !s || s === "." || s === "..")
  ) {
    return "Give a path in the skill's folder, for example reference/checklist.md.";
  }
  if (path === "SKILL.md") return "SKILL.md is the skill itself: edit it above.";
  if (existing.includes(path)) return `${path} exists already.`;
  return null;
}
