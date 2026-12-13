import { describe, expect, it } from "vitest";
import type { Role, RoleBinding } from "./api-types";
import {
  CONFIG_TABS,
  DRAFT_LEGEND,
  KILL_SWITCH_VS_WITHDRAWN,
  VERSION_LEGEND,
  configIntro,
  configViewer,
  legacyConfigTarget,
  tabBlurbs,
  versionTone,
  type ConfigPageId,
} from "./config-pages";
import { docPage, parseDoc } from "./docs";
import { readDoc } from "./docs-source";

function bind(role: Role, path: string): RoleBinding {
  return { role, path, node: path.split(".").pop()! };
}

const OWNER = [bind("platform_owner", "devleaps")];
const STANDARDS = [bind("standards_owner", "devleaps")];
const AUDITOR = [bind("auditor", "devleaps")];
const NODE_ADMIN = [bind("node_admin", "devleaps.opco-nl")];
const PAGES: ConfigPageId[] = ["overview", "drafts", "versions", "rollout", "source", "library"];
/** Words that only make sense when the config lives in a Git repository. */
const GIT_ONLY = /\b(merge|merges|pull request|commit|commits|branch|config repo)\b/i;

const text = (page: ConfigPageId, roles: RoleBinding[], mode: "git" | "managed" | null) =>
  configIntro(page, configViewer(roles, mode)).sentences.join(" ");

describe("old Config anchors (TEMPA-270)", () => {
  it("send each part of the old one-page Config to its new page", () => {
    expect(legacyConfigTarget("#edit")).toBe("/config/drafts");
    expect(legacyConfigTarget("#versions")).toBe("/config/versions");
    expect(legacyConfigTarget("#source")).toBe("/config/source");
    expect(legacyConfigTarget("#packs")).toBe("/catalogue/library#subscriptions");
    expect(legacyConfigTarget("#kill-list")).toBe("/config/rollout#withdrawn");
    expect(legacyConfigTarget("#plan")).toBe("/settings");
    expect(legacyConfigTarget("#billing")).toBe("/settings#billing");
    expect(legacyConfigTarget("#login-policy")).toBe("/settings/sign-in#login-policy");
    expect(legacyConfigTarget("#domains")).toBe("/settings/sign-in#domains");
  });

  it("keeps the query of a checkout or GitHub App return", () => {
    expect(legacyConfigTarget("#billing", "?billing=success")).toBe("/settings?billing=success#billing");
    expect(legacyConfigTarget("#source", "?github_app=bound")).toBe("/config/source?github_app=bound");
  });

  it("stays on the overview for no anchor or an unknown one", () => {
    expect(legacyConfigTarget("")).toBeNull();
    expect(legacyConfigTarget("#")).toBeNull();
    expect(legacyConfigTarget("#modes")).toBeNull();
    expect(legacyConfigTarget("#constructor")).toBeNull();
  });
});

describe("the How this works intros", () => {
  it("give every page what it is, the mode and what the viewer can do, with a doc link", () => {
    for (const page of PAGES) {
      const intro = configIntro(page, configViewer(OWNER, "managed"));
      expect(intro.sentences, page).toHaveLength(3);
      expect(intro.doc.href, page).toMatch(/^\/docs\/[a-z-]+(#[a-z0-9-]+)?$/);
    }
  });

  it("leave the mode out when it is unknown", () => {
    for (const page of PAGES) {
      expect(configIntro(page, configViewer(OWNER, null)).sentences, page).toHaveLength(2);
    }
  });

  it("show no Git-only wording to a managed tenant, editor or reader", () => {
    for (const page of PAGES) {
      for (const roles of [OWNER, STANDARDS, AUDITOR, NODE_ADMIN]) {
        expect(text(page, roles, "managed"), page).not.toMatch(GIT_ONLY);
        expect(text(page, roles, null), page).not.toMatch(GIT_ONLY);
      }
    }
    for (const tab of tabBlurbs(configViewer(OWNER, "managed"))) expect(tab.text).not.toMatch(GIT_ONLY);
  });

  it("tell a Git tenant how its repository publishes", () => {
    expect(text("overview", OWNER, "git")).toMatch(/Git repository/);
    expect(text("drafts", OWNER, "git")).toMatch(/pull request/);
    expect(text("versions", AUDITOR, "git")).toMatch(/commit on the config repository's branch/);
    expect(text("versions", AUDITOR, "managed")).toMatch(/published draft/);
  });

  it("say what an editor can do and what a reader cannot", () => {
    expect(text("drafts", OWNER, "managed")).toMatch(/You can start, upload, change and publish drafts/);
    expect(text("drafts", STANDARDS, "managed")).toMatch(
      /change their standards, skills, commands and subagents/,
    );
    expect(text("drafts", [bind("standards_owner", "devleaps.opco-nl")], "managed")).toMatch(
      /approve them on your part of the tree/,
    );
    expect(text("drafts", AUDITOR, "managed")).toMatch(/platform owners make and publish them/);
    expect(text("library", OWNER, "git")).toMatch(/You can add packs to nodes/);
    expect(text("library", AUDITOR, "git")).toMatch(/platform owners add and remove them/);
    expect(text("source", OWNER, "git")).toMatch(/connect or change the repository/);
    expect(text("source", NODE_ADMIN, "git")).toMatch(/Platform owners of the whole organisation/);
    expect(text("rollout", OWNER, "managed")).toMatch(/promote or abort/);
    expect(text("rollout", NODE_ADMIN, "managed")).toMatch(/engage and release kill switches/);
    expect(text("rollout", AUDITOR, "managed")).toMatch(/platform owners and node admins act on it/);
  });

  it("treat a platform owner of a subtree as a reader of the tenant-wide parts", () => {
    const sub = configViewer([bind("platform_owner", "devleaps.opco-nl")], "managed");
    expect(sub.canEdit).toBe(false);
    expect(sub.owner).toBe(false);
    expect(sub.canKillSwitch).toBe(true);
  });

  it("link to doc sections that exist", async () => {
    for (const page of PAGES) {
      const [slug, anchor] = configIntro(page, configViewer(OWNER, null))
        .doc.href.slice("/docs/".length)
        .split("#");
      const doc = docPage(slug!);
      expect(doc, page).toBeDefined();
      if (!anchor) continue;
      const source = await readDoc(doc!);
      expect(
        parseDoc(source ?? "").headings.map((h) => h.id),
        page,
      ).toContain(anchor);
    }
  });
});

describe("Config's tabs and legends", () => {
  it("are the overview, drafts, versions, rollout and source, in that order", () => {
    expect(CONFIG_TABS.map((t) => t.href)).toEqual([
      "/config",
      "/config/drafts",
      "/config/versions",
      "/config/rollout",
      "/config/source",
    ]);
    expect(tabBlurbs(configViewer(OWNER, "git")).map((t) => t.href)).toEqual(
      CONFIG_TABS.slice(1).map((t) => t.href),
    );
  });

  it("explain every version and draft status", () => {
    expect(VERSION_LEGEND.map((e) => e.label)).toEqual(["live", "valid", "superseded", "invalid", "pending"]);
    expect(DRAFT_LEGEND.map((e) => e.label)).toEqual(
      expect.arrayContaining(["open", "published", "discarded", "valid", "errors", "behind live"]),
    );
    expect(versionTone("live")).toBe("strong");
    expect(versionTone("invalid")).toBe("err");
    expect(versionTone("unknown")).toBe("neutral");
  });

  it("say how a kill switch differs from a withdrawn asset", () => {
    expect(KILL_SWITCH_VS_WITHDRAWN).toMatch(/kill switch falls a node/);
    expect(KILL_SWITCH_VS_WITHDRAWN).toMatch(/withdrawn asset is taken out of every profile/);
  });
});
