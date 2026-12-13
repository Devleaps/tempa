/**
 * The Library page (TEMPA-121): pure helpers for the catalogue's filters and cards, a pack's versions, the MCP
 * template values of the subscribe dialog and its preview of what changes. The rules stay in tempa-api: the
 * checks here only give the form its messages early, and the API checks everything again.
 */
import type {
  LibraryMcpTemplate,
  LibraryPackSummary,
  PackContents,
  PackKind,
  PackSubscription,
  SubscriptionPreview,
} from "./api-types";

export const KINDS: readonly { key: PackKind; label: string; one: string; many: string }[] = [
  { key: "standards", label: "Standards", one: "standard", many: "standards" },
  { key: "skills", label: "Skills", one: "skill", many: "skills" },
  { key: "commands", label: "Commands", one: "command", many: "commands" },
  { key: "agents", label: "Agents", one: "agent", many: "agents" },
  { key: "policies", label: "Policy bundles", one: "policy bundle", many: "policy bundles" },
  { key: "mcp", label: "MCP templates", one: "MCP template", many: "MCP templates" },
];

/** The kinds of assets a pack holds, in the catalogue's order. */
export function kindsOf(contents: PackContents | undefined): PackKind[] {
  return KINDS.filter((k) => (contents?.[k.key]?.length ?? 0) > 0).map((k) => k.key);
}

/** "2 standards, 1 policy bundle". */
export function contentSummary(contents: PackContents | undefined): string {
  const parts = KINDS.flatMap((k) => {
    const n = contents?.[k.key]?.length ?? 0;
    return n ? [`${n} ${n === 1 ? k.one : k.many}`] : [];
  });
  return parts.length ? parts.join(", ") : "No assets";
}

/** Who publishes a pack, as the viewer reads it: Tempa, the tenant's partner, or the tenant itself. */
export function publisherLabel(pack: LibraryPackSummary, tenant: string): string {
  if (pack.from_partner) return `from ${pack.from_partner.name}`;
  if (pack.publisher === "tempa") return "Tempa";
  if (pack.publisher === tenant) return "Yours";
  return pack.publisher;
}

export function publisherOptions(
  packs: LibraryPackSummary[],
  tenant: string,
): { value: string; label: string }[] {
  const seen = new Map<string, string>();
  for (const p of packs) if (!seen.has(p.publisher)) seen.set(p.publisher, publisherLabel(p, tenant));
  return [...seen].map(([value, label]) => ({ value, label }));
}

export interface LibraryFilter {
  q: string;
  /** A publisher id, or "" for all. */
  publisher: string;
  kind: PackKind | "";
  subscribed: "" | "yes" | "no";
}

export const NO_FILTER: LibraryFilter = { q: "", publisher: "", kind: "", subscribed: "" };

/** A pack's subscription unless it ended: one per pack and tenant. */
export function currentSubscription(pack: string, subs: PackSubscription[]): PackSubscription | null {
  return subs.find((s) => s.pack === pack && s.status !== "ended") ?? null;
}

function matches(pack: LibraryPackSummary, q: string): boolean {
  if (!q) return true;
  const names = Object.values(pack.contents ?? {}).flat();
  const haystack = [pack.id, pack.name, pack.description, ...names].join("\n").toLowerCase();
  return haystack.includes(q);
}

export function filterPacks(
  packs: LibraryPackSummary[],
  subs: PackSubscription[],
  filter: LibraryFilter,
): LibraryPackSummary[] {
  const q = filter.q.trim().toLowerCase();
  return packs.filter((p) => {
    if (!matches(p, q)) return false;
    if (filter.publisher && p.publisher !== filter.publisher) return false;
    if (filter.kind && !kindsOf(p.contents).includes(filter.kind)) return false;
    const subscribed = currentSubscription(p.id, subs) !== null;
    if (filter.subscribed === "yes" && !subscribed) return false;
    if (filter.subscribed === "no" && subscribed) return false;
    return true;
  });
}

/** The versions a subscription can pin: latest (which follows updates as proposals) or an installable one. */
export function versionChoices(pack: LibraryPackSummary): { value: string; label: string }[] {
  const pinned = pack.versions
    .filter((v) => v.installable)
    .map((v) => ({ value: v.version, label: v.version }));
  if (!pack.latest) return pinned;
  return [{ value: "latest", label: `Latest (${pack.latest}), updates come as proposals` }, ...pinned];
}

// --- file previews ------------------------------------------------------------------------------------------

/** Markdown is rendered (safely, TEMPA-086's renderer); Rego, YAML and anything else shows as monospace. */
export function previewFormat(path: string): "markdown" | "code" {
  return /\.(md|markdown)$/i.test(path) ? "markdown" : "code";
}

/** A Markdown file's YAML frontmatter (shown as code) apart from its body (rendered). */
export function splitFrontmatter(text: string): { frontmatter: string | null; body: string } {
  const source = text.replace(/\r\n?/g, "\n");
  const end = source.startsWith("---\n") ? source.indexOf("\n---", 3) : -1;
  if (end === -1) return { frontmatter: null, body: source };
  const next = source.indexOf("\n", end + 4);
  return { frontmatter: source.slice(4, end), body: next === -1 ? "" : source.slice(next + 1) };
}

// --- MCP template values ----------------------------------------------------------------------------------

/** What a subscriber may fill into an MCP template's URL (tempa_config.model.PLACEHOLDER_VALUE). */
export const PLACEHOLDER_VALUE = /^[A-Za-z0-9._~:-]{1,253}$/;

export type McpValues = Record<string, Record<string, string>>;

/**
 * The subscribe form's MCP template values, checked: a template left empty is left out (its endpoint is not
 * added) unless the adopted default settings use it (`needed`); once one of its placeholders is given, all
 * are needed. `body` holds the complete, valid templates only; `errors` is keyed `template.placeholder`.
 */
export function checkMcpValues(
  templates: LibraryMcpTemplate[],
  values: McpValues,
  needed: string[],
): { errors: Record<string, string>; body: McpValues; filled: string[] } {
  const errors: Record<string, string> = {};
  const body: McpValues = {};
  for (const template of templates) {
    const given = Object.fromEntries(
      template.placeholders.map((p) => [p.name, (values[template.name]?.[p.name] ?? "").trim()]),
    );
    const any = Object.values(given).some(Boolean);
    if (!any && !needed.includes(template.name)) continue;
    let ok = true;
    for (const p of template.placeholders) {
      const value = given[p.name]!;
      const problem = !value
        ? "Required"
        : PLACEHOLDER_VALUE.test(value)
          ? null
          : "Use letters, digits and . _ ~ : - only (a host or a name)";
      if (problem) {
        errors[`${template.name}.${p.name}`] = problem;
        ok = false;
      }
    }
    if (ok) body[template.name] = given;
  }
  return { errors, body, filled: Object.keys(body) };
}

/** A template's URL with the values given so far; the rest stay `{{placeholder}}`. */
export function fillUrl(url: string, values: Record<string, string>): string {
  return url.replace(/\{\{\s*([^{}\s]*)\s*\}\}/g, (whole, name: string) => values[name]?.trim() || whole);
}

// --- the preview of what subscribing changes ----------------------------------------------------------------

function scalar(value: string): string {
  return /^[\w./@+-]+$/.test(value) ? value : JSON.stringify(value);
}

/** A setting's value in one line, in the flow style of a node.yaml (`{mode: extendable, add: [a]}`). */
export function settingText(value: unknown): string {
  if (value === undefined || value === null) return "";
  if (Array.isArray(value)) return `[${value.map(settingText).join(", ")}]`;
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return `{${entries.map(([k, v]) => `${k}: ${settingText(v)}`).join(", ")}}`;
  }
  return typeof value === "string" ? scalar(value) : String(value);
}

export interface PreviewRow {
  key: string;
  before: string | null;
  after: string | null;
  /** adopted: the pack's default for a key the node did not set; kept: the node's own mode stays. */
  note: "adopted" | "kept" | null;
}

/** The node settings that change, before and after, with where the new value comes from. */
export function previewRows(preview: SubscriptionPreview): PreviewRow[] {
  const { before, after } = preview.settings;
  return [...preview.changed].sort().map((key) => ({
    key,
    before: key in before ? settingText(before[key]) : null,
    after: key in after ? settingText(after[key]) : null,
    note: preview.adopted.includes(key) ? "adopted" : preview.kept.includes(key) ? "kept" : null,
  }));
}
