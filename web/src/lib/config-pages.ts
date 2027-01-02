/**
 * The Config section's sub-pages: the tab bar, where an old `/config#anchor` link goes now, the "How this
 * works" intro of each page by the viewer's role and the tenant's mode, and the status legends. Pure, so every
 * combination is tested without React.
 */
import type { ConfigMode, RoleBinding } from "./api-types";
import { onTenant } from "./nav";
import { hasPermission } from "./permissions";

/** The organisation's limits and retention: the first Settings page, unless a module brings its own. */
export const LIMITS_HREF = "/settings/limits";

export interface SubNavLink {
  href: string;
  label: string;
}

/** The Config section's tabs, in reading order; each is a page of its own. */
export const CONFIG_TABS: readonly SubNavLink[] = [
  { href: "/config", label: "Overview" },
  { href: "/config/drafts", label: "Drafts and approvals" },
  { href: "/config/versions", label: "Versions" },
  { href: "/config/rollout", label: "Rollout and safety" },
  { href: "/config/source", label: "Source and publishing" },
];

/**
 * The organisation's settings: limits and retention, sign-in, every member's connected apps (your own are under
 * Me) where the audit log is forwarded, and the Git hosts whose pull requests are checked.
 */
export const SETTINGS_TABS: readonly SubNavLink[] = [
  { href: LIMITS_HREF, label: "Limits and retention" },
  { href: "/settings/sign-in", label: "Sign-in and domains" },
  { href: "/settings/connections", label: "Connected apps" },
  { href: "/settings/audit-forwarding", label: "Audit forwarding" },
  { href: "/settings/trail-check", label: "Pull request checks" },
];

/**
 * The first Settings page: the first of the modules' Settings pages (`moduleLinks("settingsLinks", me)`,
 * docs/modules.md), else the core's limits and retention.
 */
export function firstSettingsHref(links: readonly SubNavLink[] = []): string {
  return links[0]?.href ?? LIMITS_HREF;
}

/**
 * The Settings tabs: the modules' Settings pages first, standing in for the core's limits and retention (a
 * module's page shows them too); without any, the core's tabs.
 */
export function settingsTabs(links: readonly SubNavLink[] = []): readonly SubNavLink[] {
  if (!links.length) return SETTINGS_TABS;
  return [...links, ...SETTINGS_TABS.filter((tab) => tab.href !== LIMITS_HREF)];
}

/**
 * Where an anchor of the old one-page Config goes now (`#source` from the GitHub App, bookmarks and e-mails). The
 * query is kept (`?github_app=bound`). The plan's old anchors go to Settings, which opens its first page. Null: not
 * a known anchor, stay on the overview.
 */
const LEGACY_ANCHORS: Record<string, string> = {
  edit: "/config/drafts",
  versions: "/config/versions",
  source: "/config/source",
  packs: "/catalogue/library#subscriptions",
  "kill-list": "/config/rollout#withdrawn",
  plan: "/settings",
  billing: "/settings#billing",
  "login-policy": "/settings/sign-in#login-policy",
  domains: "/settings/sign-in#domains",
};

export function legacyConfigTarget(hash: string, search = ""): string | null {
  const name = hash.replace(/^#/, "");
  const target = Object.hasOwn(LEGACY_ANCHORS, name) ? LEGACY_ANCHORS[name] : undefined;
  if (!target) return null;
  const query = search && search !== "?" ? (search.startsWith("?") ? search : `?${search}`) : "";
  const [path, anchor] = target.split("#");
  return `${path}${query}${anchor ? `#${anchor}` : ""}`;
}

/** What the viewer may do in Config, from their roles; the tenant-wide ones need the tenant node itself. */
export interface ConfigViewer {
  /** The tenant's source of truth; null when it could not be read (then no mode-specific sentence). */
  mode: ConfigMode | null;
  /** Start and change drafts, subscribe packs (`config.edit` on the tenant). */
  canEdit: boolean;
  /**
   * Start drafts and change their standards, skills, commands and subagents (`config.edit_content` on the
   * tenant: standards owners, TEMPA-280; platform owners too).
   */
  canEditContent: boolean;
  /** Publish drafts, promote and abort a staged rollout (`config.publish` on the tenant). */
  canPublish: boolean;
  /** Approve drafts on part of the tree (`config.approve` somewhere). */
  canApprove: boolean;
  /** Engage and release kill switches (`config.kill_switch` somewhere). */
  canKillSwitch: boolean;
  /** Change where the config comes from (`tenant.settings` on the tenant). */
  owner: boolean;
}

export function configViewer(roles: RoleBinding[], mode: ConfigMode | null): ConfigViewer {
  return {
    mode,
    canEdit: onTenant(roles, "config.edit"),
    canEditContent: onTenant(roles, "config.edit_content"),
    canPublish: onTenant(roles, "config.publish"),
    canApprove: hasPermission(roles, "config.approve"),
    canKillSwitch: hasPermission(roles, "config.kill_switch"),
    owner: onTenant(roles, "tenant.settings"),
  };
}

export type ConfigPageId = "overview" | "drafts" | "versions" | "rollout" | "source" | "library";

export interface Intro {
  /** Two or three sentences: what it is, how it works in this tenant's mode, what the viewer can do. */
  sentences: string[];
  doc: { href: string; label: string };
}

/** One line on how the two emergency tools differ, shown wherever both are. */
export const KILL_SWITCH_VS_WITHDRAWN =
  "A kill switch falls a node and everything below it back to an earlier or minimal profile; a withdrawn asset is taken out of every profile, whatever the config says.";

type Text = (v: ConfigViewer) => string;
interface IntroSource {
  what: string;
  git: Text;
  managed: Text;
  can: Text;
  doc: { href: string; label: string };
}

const INTROS: Record<ConfigPageId, IntroSource> = {
  overview: {
    what: "Config is what Tempa puts into every developer's coding agent: the tree of teams, the standards, skills and policies per node, and how strictly each level may change what the levels above set.",
    git: () =>
      "Your config lives in a Git repository: Tempa validates every commit on its branch and publishes the valid ones as the live version.",
    managed: () =>
      "Your config is managed in Tempa: you change it in a draft and publish the draft as the live version.",
    can: (v) =>
      v.canEdit
        ? "You can change it: start in Drafts and approvals, then follow the version through Rollout and safety."
        : "You can read every part of it; platform owners make the changes.",
    doc: { href: "/docs/config", label: "Config as code" },
  },
  drafts: {
    what: "A draft is a change that is not live yet: edit its tree, assets, policies and files, check the diff against live and a preview of any node, then publish it.",
    git: () =>
      "Your config lives in Git, so a draft is not published here: commit its files to the repository, or open a pull request from it, and the merge publishes it.",
    managed: () =>
      "Publishing a draft makes it the live version, or stages it on a few nodes first; when your organisation asks for approvals, a draft needs them before it can be published.",
    can: (v) =>
      v.canEdit
        ? v.canPublish
          ? "You can start, upload, change and publish drafts."
          : "You can start, upload and change drafts; platform owners publish them."
        : v.canEditContent
          ? "You can start drafts and change their standards, skills, commands and subagents, and approve drafts someone else changed; platform owners publish them."
          : v.canApprove
            ? "You can read and preview drafts, and approve them on your part of the tree."
            : "You can read and preview drafts; platform owners make and publish them.",
    doc: { href: "/docs/config#drafts-change-the-config-in-tempa", label: "Drafts" },
  },
  versions: {
    what: "Every config Tempa receives becomes a version once it is validated. One version is live: developers get it at their next sync, unless a staged rollout or a kill switch says otherwise.",
    git: () => "Each commit on the config repository's branch makes a version.",
    managed: () => "Each published draft makes a version.",
    can: (v) =>
      v.canPublish
        ? "When a version breaks something, fall back with a kill switch on Rollout and safety."
        : "You can read every version and its issues; platform owners publish new ones.",
    doc: { href: "/docs/config#publishing-webhook-versions-and-rollback", label: "Publishing and versions" },
  },
  rollout: {
    what: "Which version each node gets: the live one, a version staged on a few canary nodes first, or the fallback of a kill switch. Withdrawn assets are listed here too.",
    git: () =>
      "Commits to your config repository go live on every node at once; staging on canary nodes is for drafts published in Tempa.",
    managed: () =>
      "Stage a draft on canary nodes when you publish it, then promote it to every node or abort it here.",
    can: (v) =>
      v.canPublish
        ? "You can promote or abort a staged rollout, and engage or release kill switches."
        : v.canKillSwitch
          ? "You can engage and release kill switches on your part of the tree; platform owners promote and abort rollouts."
          : "You can see which version every node in your part of the tree gets; platform owners and node admins act on it.",
    doc: {
      href: "/docs/config#staged-rollout-and-kill-switches-tempa-091",
      label: "Rollout and kill switches",
    },
  },
  source: {
    what: "Where the config comes from and how a change becomes live: Tempa itself, or a Git repository Tempa follows.",
    git: () =>
      "Tempa follows your repository's branch through a push webhook and a regular catch-up, and validates every commit before it publishes it.",
    managed: () =>
      "Tempa is the source of truth: drafts are published here and no repository is followed. You can connect one later.",
    can: (v) =>
      v.owner
        ? "You can connect or change the repository, sync it now, set up the webhook and switch the source of truth."
        : "Platform owners of the whole organisation change these settings; you can see where the config comes from.",
    doc: { href: "/docs/config#git-sources-any-git-url-tempa-079", label: "Config sources" },
  },
  library: {
    what: "Ready-made packs of standards, skills, commands, agents and policies. Adding a pack to a node subscribes it, pinned to a version, through a draft; a newer version arrives as a draft to review.",
    git: () => "In your setup that draft becomes a change for your config repository.",
    managed: () => "You review and publish that draft like any other.",
    can: (v) =>
      v.canEdit
        ? "You can add packs to nodes, unsubscribe and look for updates."
        : "You can browse every pack and see the subscriptions; platform owners add and remove them.",
    doc: { href: "/docs/library#subscriptions-tempa-118", label: "The starter library" },
  },
};

export function configIntro(page: ConfigPageId, viewer: ConfigViewer): Intro {
  const source = INTROS[page];
  const mode =
    viewer.mode === "git" ? source.git(viewer) : viewer.mode === "managed" ? source.managed(viewer) : null;
  return { sentences: [source.what, ...(mode ? [mode] : []), source.can(viewer)], doc: source.doc };
}

export interface LegendEntry {
  label: string;
  tone: "ok" | "err" | "neutral" | "strong" | "warn";
  meaning: string;
}

/** What a version's status means (`config_versions.status`, plus live). */
export const VERSION_LEGEND: readonly LegendEntry[] = [
  { label: "live", tone: "strong", meaning: "what developers get now" },
  { label: "valid", tone: "ok", meaning: "passed validation, not live (for example staged on canary nodes)" },
  { label: "superseded", tone: "neutral", meaning: "was live; a fallback can still use it" },
  { label: "invalid", tone: "err", meaning: "failed validation and never goes live; see its issues" },
  { label: "pending", tone: "neutral", meaning: "received, still being validated" },
];

/** What a draft's status and checks mean. */
export const DRAFT_LEGEND: readonly LegendEntry[] = [
  { label: "open", tone: "ok", meaning: "can still be changed and published" },
  { label: "published", tone: "strong", meaning: "became a version" },
  { label: "discarded", tone: "neutral", meaning: "closed without publishing" },
  { label: "valid", tone: "ok", meaning: "the validator has no errors" },
  { label: "errors", tone: "err", meaning: "fix them before it can be published" },
  { label: "behind live", tone: "warn", meaning: "another version went live since; rebase it" },
];

/** What each Config tab is for, on the overview; the drafts line follows the mode. */
export function tabBlurbs(viewer: ConfigViewer): (SubNavLink & { text: string })[] {
  const drafts =
    viewer.mode === "git"
      ? "Change the config in a draft: its tree, assets, policies and files, with the diff and a preview of any node; then take it to your repository."
      : "Change the config in a draft: its tree, assets, policies and files, with the diff and a preview of any node; get it approved and publish it.";
  const text: Record<string, string> = {
    "/config/drafts": drafts,
    "/config/versions":
      "Every version Tempa validated, which one is live, and the issues of the ones that failed.",
    "/config/rollout":
      "Which version each node gets: staged rollouts, kill switches for emergencies, and withdrawn assets.",
    "/config/source":
      "Where the config comes from, how it is synced and published, and who must approve a change.",
  };
  return CONFIG_TABS.flatMap((t) => (text[t.href] ? [{ ...t, text: text[t.href]! }] : []));
}

/** A version's badge tone by status. */
export function versionTone(status: string): LegendEntry["tone"] {
  return VERSION_LEGEND.find((e) => e.label === status)?.tone ?? "neutral";
}
