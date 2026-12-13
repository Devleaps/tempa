/**
 * The "Add a team" shortcut on the Tree page: it opens the open draft (or a new one) on the Tree tab with the
 * add-node panel for the chosen parent, through a link the draft page reads. Pure, so the target is tested.
 */
import type { ConfigDraft, NodeKindName } from "./api-types";
import { childKinds, validNodeId } from "./tree-editor";

export type DraftTab = "tree" | "assets" | "policies" | "files" | "diff" | "preview";
const TABS: readonly DraftTab[] = ["tree", "assets", "policies", "files", "diff", "preview"];

/** What a draft link asks the editor to open: a tab, and on the Tree tab the add panel under `parent`. */
export interface DraftLink {
  tab: DraftTab;
  add: { parent: string; kind: Exclude<NodeKindName, "tenant"> | null } | null;
}

/** The draft to add to: the most recently changed open one (the list comes newest first), else none. */
export function pickOpenDraft(drafts: readonly ConfigDraft[]): ConfigDraft | null {
  return drafts.find((d) => d.status === "open") ?? null;
}

const KINDS: readonly NodeKindName[] = ["tenant", "opco", "dept", "team", "project"];

function isKind(kind: string): kind is NodeKindName {
  return (KINDS as readonly string[]).includes(kind);
}

/** May a node of this kind have a team below it (tenant, opco, department)? */
export function canHoldTeam(kind: string): boolean {
  return isKind(kind) && childKinds(kind).includes("team");
}

/** The draft page, on the Tree tab with the add panel for a team under `parent`. */
export function addNodeHref(draftId: string, parent: string, kind: NodeKindName = "team"): string {
  const query = new URLSearchParams({ tab: "tree", add: parent, kind });
  return `/config/drafts/${encodeURIComponent(draftId)}?${query.toString()}`;
}

/** The draft page's query read back; anything unknown falls back to the Tree tab without a panel. */
export function parseDraftLink(query: Record<string, string | string[] | undefined>): DraftLink {
  const one = (key: string) => (typeof query[key] === "string" ? (query[key] as string) : "");
  const tab = TABS.find((t) => t === one("tab")) ?? "tree";
  const parent = one("add");
  if (tab !== "tree" || !validNodeId(parent)) return { tab, add: null };
  const kind = one("kind");
  return { tab, add: { parent, kind: isKind(kind) && kind !== "tenant" ? kind : null } };
}
