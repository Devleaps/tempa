/**
 * The Drafts page (TEMPA-084): pure helpers for its views. A draft is a change to the tenant's config that is
 * not live yet; the page lists drafts, edits one file at a time, shows the diff and a preview of a node's
 * effective profile with the draft next to live, and publishes (managed tenants) after a confirmation. An
 * uploaded config package (TEMPA-082) becomes such a draft (`uploadPackage`).
 */
import type { Profile } from "@/generated";
import { ApiError, buildPath, errorDetail } from "./api";
import type {
  AnyDraftOrigin,
  ConfigDraft,
  ConfigIssue,
  DraftApprovals,
  DraftSemantic,
  PackDraftOrigin,
  RoleBinding,
} from "./api-types";
import { BFF_PREFIX, MAX_UPLOAD_BYTES } from "./bff";
import { canOnPath, scopesFor, type Permission } from "./permissions";

/** Drafts are changed (config.edit) and published (config.publish) on the tenant node only. */
export function canOnTenant(roles: RoleBinding[], permission: Permission): boolean {
  return scopesFor(roles, permission).some((path) => !path.includes("."));
}

/**
 * What the viewer may change in drafts: everything (config.edit), only the standards, skills, commands and
 * subagents (config.edit_content, standards owners, TEMPA-280), or nothing. Both on the tenant node.
 */
export type DraftAccess = "all" | "content" | "none";

export function draftAccess(roles: RoleBinding[]): DraftAccess {
  if (canOnTenant(roles, "config.edit")) return "all";
  if (canOnTenant(roles, "config.edit_content")) return "content";
  return "none";
}

/** A content-only author discards only a draft they started; with config.edit any draft. */
export function mayDiscard(access: DraftAccess, draft: ConfigDraft, email: string | undefined): boolean {
  if (access === "all") return true;
  return access === "content" && !!email && draft.created_by?.toLowerCase() === email.toLowerCase();
}

export function issueText(issue: ConfigIssue): string {
  const where = issue.file ? `${issue.file}${issue.line ? `:${issue.line}` : ""}: ` : "";
  return `${where}${issue.level && issue.level !== "error" ? `${issue.level}: ` : ""}${issue.message ?? ""}`;
}

export type DiffLineKind = "meta" | "hunk" | "add" | "del" | "context";

/** How to show one line of a unified diff. */
export function diffLineKind(line: string): DiffLineKind {
  if (line.startsWith("+++ ") || line.startsWith("--- ") || line.startsWith("\\ ")) return "meta";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  return "context";
}

export function diffLines(diff: string): { kind: DiffLineKind; text: string }[] {
  const lines = diff.endsWith("\n") ? diff.slice(0, -1).split("\n") : diff.split("\n");
  return lines.map((text) => ({ kind: diffLineKind(text), text }));
}

const ASSET_LABELS: Record<string, string> = {
  standard: "standards",
  skill: "skills",
  command: "commands",
  agent: "subagents",
  mcp: "MCP endpoints",
  bundle: "policy bundles",
};

function list(items: string[]): string {
  return items.join(", ");
}

/** The semantic diff in sentences, for the diff view ("Nodes added: team-web"). Empty: nothing changes. */
export function semanticLines(semantic: DraftSemantic): string[] {
  const lines: string[] = [];
  if (semantic.nodes.added.length) lines.push(`Nodes added: ${list(semantic.nodes.added)}`);
  if (semantic.nodes.removed.length) lines.push(`Nodes removed: ${list(semantic.nodes.removed)}`);
  for (const node of semantic.nodes.changed) {
    const parts: string[] = [];
    if (node.fields.length) parts.push(`fields ${list(node.fields)}`);
    const { added, removed, changed } = node.settings;
    if (added.length) parts.push(`settings added ${list(added)}`);
    if (removed.length) parts.push(`settings removed ${list(removed)}`);
    if (changed.length) parts.push(`settings changed ${list(changed)}`);
    lines.push(`${node.node}: ${parts.join("; ")}`);
  }
  if (semantic.tenant.length) lines.push(`Tenant: ${list(semantic.tenant)} changed`);
  for (const [kind, change] of Object.entries(semantic.assets)) {
    const label = ASSET_LABELS[kind] ?? kind;
    if (change.added.length) lines.push(`${label} added: ${list(change.added)}`);
    if (change.removed.length) lines.push(`${label} removed: ${list(change.removed)}`);
    if (change.changed.length) lines.push(`${label} changed: ${list(change.changed)}`);
  }
  if (semantic.steps_changed) lines.push("The step model changed");
  const packs = semantic.packs;
  if (packs?.added.length) lines.push(`Library packs added: ${list(packs.added)}`);
  if (packs?.removed.length) lines.push(`Library packs removed: ${list(packs.removed)}`);
  for (const change of packs?.changed ?? []) {
    lines.push(`Library pack ${change.pack}: ${change.from} → ${change.to}`);
  }
  return lines;
}

export interface ProfileRow {
  label: string;
  draft: string[];
  live: string[];
  added: string[];
  removed: string[];
}

function rows(profile: Profile | null): Record<string, string[]> {
  if (!profile) return {};
  const names = (items: { name: string }[]) => items.map((i) => i.name);
  return {
    Standards: names(profile.standards),
    Skills: names(profile.skills),
    Commands: names(profile.commands),
    Subagents: names(profile.agents),
    "Policy bundles": names(profile.policies.bundles),
    "MCP endpoints": names(profile.mcp),
    "Default decision": [profile.policies.default_decision],
    // TEMPA-294: closed is the offline default deny the CLI applies when it cannot get a decision.
    "Fail mode": [profile.offline.default_decision === "deny" ? "closed" : "ask"],
    Deny: profile.permissions.deny,
    Ask: profile.permissions.ask,
    Allow: profile.permissions.allow,
  };
}

/** The draft's and live's effective profile side by side, per item kind, with what the draft adds or
 * removes. A side without the node is empty. */
export function compareProfiles(draft: Profile | null, live: Profile | null): ProfileRow[] {
  const a = rows(draft);
  const b = rows(live);
  const labels = Object.keys(draft ? a : b);
  return labels.map((label) => {
    const d = a[label] ?? [];
    const l = b[label] ?? [];
    return {
      label,
      draft: d,
      live: l,
      added: d.filter((x) => !l.includes(x)),
      removed: l.filter((x) => !d.includes(x)),
    };
  });
}

/** A draft's approvals in a sentence (TEMPA-088), or null when it needs none. */
export function approvalText(approvals: DraftApprovals | undefined): string | null {
  if (!approvals || approvals.required === 0) return null;
  const who = approvals.approvals.map((a) => a.approver).join(", ");
  const given = `${approvals.given} of ${approvals.required} approval${approvals.required === 1 ? "" : "s"}`;
  return `${given} from ${approvals.level} (${approvals.level_kind}) or above${who ? `: ${who}` : ""}.`;
}

/** Whether the viewer may approve the draft's current revision: `config.approve` on its level or above,
 * and never a draft they changed. tempa-api checks it again. */
export function canApprove(
  roles: RoleBinding[],
  approvals: DraftApprovals | undefined,
  email: string,
): boolean {
  if (!approvals || approvals.required === 0) return false;
  if (approvals.authors.some((a) => a.toLowerCase() === email.toLowerCase())) return false;
  return canOnPath(roles, "config.approve", approvals.level_path);
}

/** What the page says next to the publish button. */
export function publishHint(draft: ConfigDraft): string {
  if (draft.publish.allowed) return "Publishing makes this draft the live config for every developer.";
  return draft.publish.reason ?? "This draft cannot be published.";
}

// --- config packages (TEMPA-082) ------------------------------------------------------------------------

const PACKAGE_SUFFIXES = [".zip", ".tar.gz", ".tgz"];

/** Why a chosen file cannot be uploaded as a config package, or null (tempa-api checks it again). */
export function uploadProblem(file: { name: string; size: number }): string | null {
  if (!PACKAGE_SUFFIXES.some((suffix) => file.name.toLowerCase().endsWith(suffix))) {
    return "Choose a .zip or .tar.gz of the config tree.";
  }
  if (file.size === 0) return "The file is empty.";
  if (file.size > MAX_UPLOAD_BYTES) return `The file is larger than ${MAX_UPLOAD_BYTES / 1024 / 1024} MiB.`;
  return null;
}

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
}

const PACK_KIND_TEXT: Record<PackDraftOrigin["kind"], string> = {
  subscribe: "Subscribes to",
  update: "Updates to",
  unsubscribe: "Unsubscribes from",
};

function packList(packs: { pack: string; version: string }[]): string {
  return packs.map((p) => `${p.pack} ${p.version}`).join(", ");
}

/** A few words on where a draft came from, for the drafts list. */
export function originLabel(origin: AnyDraftOrigin): string {
  if (origin.source === "pack") return `${origin.kind} ${origin.pack} ${origin.version}`;
  if (origin.source === "partner") return `initial setup from ${origin.partner}`;
  if (origin.source === "installation") return "initial setup";
  return `uploaded ${origin.filename}`;
}

/** Where a draft came from, in a sentence for the draft page: an upload, a library pack subscription
 * (TEMPA-118), whose files under packs/ change only through the pack, or a new client's initial setup with
 * its partner's default packs (TEMPA-169). */
export function originText(origin: AnyDraftOrigin): string {
  if (origin.source === "pack") {
    return `${PACK_KIND_TEXT[origin.kind]} the library pack ${origin.pack} ${origin.version}. Files under packs/ change only through the pack.`;
  }
  if (origin.source === "partner") {
    return `The first config of this tenant with the default packs of its partner ${origin.partner}: ${packList(origin.packs)}. Once published they are subscriptions like any other: updates come as proposals, and you can unsubscribe.`;
  }
  if (origin.source === "installation") {
    return `The first config of this tenant with Tempa's baseline packs: ${packList(origin.packs)}. They are subscriptions like any other: updates come as proposals, and you can change their settings or unsubscribe.`;
  }
  const details = [origin.format, size(origin.size)];
  if (origin.stripped) details.push(`folder ${origin.stripped}/ stripped`);
  if (origin.skipped) details.push(`${origin.skipped} metadata entries left out`);
  return `Uploaded from ${origin.filename} (${details.join(", ")}), ${origin.sha256.slice(0, 19)}…`;
}

/** The parts of XMLHttpRequest an upload uses (a fake one in tests). */
export interface UploadXhr {
  open(method: string, url: string): void;
  setRequestHeader(name: string, value: string): void;
  send(body: Blob): void;
  readonly status: number;
  readonly responseText: string;
  upload: {
    onprogress: ((event: { loaded: number; total: number; lengthComputable: boolean }) => void) | null;
  };
  onload: (() => void) | null;
  onerror: (() => void) | null;
}

/**
 * Upload a config package through the BFF proxy, reporting progress (0 to 1) while the file is sent; the
 * answer is the new draft. XMLHttpRequest, because fetch cannot report an upload's progress.
 */
export function uploadPackage(
  file: Blob & { name: string },
  options: {
    title?: string;
    onProgress?: (fraction: number) => void;
    xhr?: () => UploadXhr;
  } = {},
): Promise<ConfigDraft> {
  const query = { filename: file.name, title: options.title?.trim() || undefined };
  const url = `${BFF_PREFIX}${buildPath("uploadConfig", {}, query)}`;
  return new Promise((resolve, reject) => {
    const xhr = options.xhr ? options.xhr() : (new XMLHttpRequest() as unknown as UploadXhr);
    xhr.open("POST", url);
    xhr.setRequestHeader("content-type", "application/octet-stream");
    xhr.setRequestHeader("accept", "application/json");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) options.onProgress?.(event.loaded / event.total);
    };
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        body = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        options.onProgress?.(1);
        resolve(body as ConfigDraft);
      } else {
        reject(new ApiError("uploadConfig", xhr.status, errorDetail(body, "the upload failed")));
      }
    };
    xhr.onerror = () => reject(new ApiError("uploadConfig", 0, "tempa-web could not be reached"));
    xhr.send(file);
  });
}

/** A new file's path: relative, no empty, `.` or `..` segments (the API checks it again). */
export function looksLikePath(path: string): boolean {
  const p = path.trim();
  if (!p || p.startsWith("/") || p.includes("\\")) return false;
  return p.split("/").every((part) => part !== "" && part !== "." && part !== "..");
}
