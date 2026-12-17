import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ConfigVersion, VersionDiff } from "@/lib/api-types";
import { configHome, type ConfigHome } from "@/lib/config-home";
import { VersionCompare, VersionDetail, VersionsTable } from "./version-views";

const INSTALLATION = { url: "https://github.com/Devleaps/tempa-config-example", branch: "main" };
const MANAGED: ConfigHome = configHome(
  { mode: "managed", source: null, source_from: "default" },
  INSTALLATION,
);
const OWN_REPO: ConfigHome = configHome(
  {
    mode: "git",
    source: { kind: "github", repo: "Coa/tempa-config", branch: "prod", path: "" },
    source_from: "tenant",
  },
  INSTALLATION,
);
const SHA = "0123456789abcdef0123456789abcdef01234567";
const DRAFT_ID = "5f0c2a9e-1b2c-4d5e-8f90-123456789abc";

function version(overrides: Partial<ConfigVersion> = {}): ConfigVersion {
  return {
    id: "11111111-2222-4333-8444-555555555555",
    sha: SHA,
    source_ref: SHA,
    base_sha: SHA,
    overlay_sha: null,
    overlay_repo: null,
    source: "github",
    origin: "git",
    created_by: "github:octo",
    created_at: "2026-11-01T09:00:00+00:00",
    status: "superseded",
    live: false,
    errors: [],
    validated_at: "2026-11-01T09:00:01+00:00",
    published_at: "2026-11-01T09:00:02+00:00",
    draft: null,
    rolled_back: null,
    ...overrides,
  };
}

const FROM_DRAFT = version({
  id: "22222222-2222-4333-8444-555555555555",
  sha: DRAFT_ID,
  source_ref: DRAFT_ID,
  base_sha: null,
  source: "ui",
  origin: "draft",
  created_by: "owner@example.com",
  status: "live",
  live: true,
  draft: { id: DRAFT_ID, title: "Add team web", status: "published", pack: null },
  errors: [{ file: "tenant.yaml", line: 2, message: "an old setting", level: "warning" }],
});

describe("the versions list", () => {
  it("shows where each version came from and who published it", () => {
    const html = renderToStaticMarkup(<VersionsTable versions={[FROM_DRAFT, version()]} home={OWN_REPO} />);
    expect(html).toContain(">Source<");
    expect(html).toContain(">Published by<");
    expect(html).toContain("Draft");
    expect(html).toContain("Add team web");
    expect(html).toContain("owner@example.com");
    expect(html).toContain("Git sync");
    expect(html).toContain("octo (GitHub push)");
    expect(html).toContain(`href="/config/versions?version=${FROM_DRAFT.id}"`);
  });

  it("links a Git tenant's commits to its own repo, never the installation's, and nothing else", () => {
    const html = renderToStaticMarkup(<VersionsTable versions={[FROM_DRAFT, version()]} home={OWN_REPO} />);
    expect(html).toContain(`https://github.com/Coa/tempa-config/commit/${SHA}`);
    expect(html).not.toContain("tempa-config-example");
    expect(html.match(/\/commit\//g)).toHaveLength(1);
  });

  it("shows no Git links at all for a managed tenant, also for versions synced before", () => {
    const html = renderToStaticMarkup(<VersionsTable versions={[FROM_DRAFT, version()]} home={MANAGED} />);
    expect(html).not.toContain("github.com");
    expect(html).not.toContain("/commit/");
  });
});

describe("a version opened", () => {
  it("shows its source, author, draft, issues and files, and one file read-only", () => {
    const html = renderToStaticMarkup(
      <VersionDetail
        version={FROM_DRAFT}
        home={MANAGED}
        files={[
          { path: "tenant.yaml", blob: "b1", mode: "100644", size: 40 },
          { path: "nodes/web/node.yaml", blob: "b2", mode: "100644", size: 2048 },
        ]}
        file={{ path: "tenant.yaml", text: "id: coa\nname: <Coa>\n" }}
      />,
    );
    expect(html).toContain("Draft");
    expect(html).toContain("owner@example.com");
    expect(html).toContain(`href="/config/drafts/${DRAFT_ID}"`);
    expect(html).toContain("Add team web");
    expect(html).toContain("tenant.yaml:2: warning: an old setting");
    expect(html).toContain(
      `href="/config/versions?version=${FROM_DRAFT.id}&amp;file=nodes%2Fweb%2Fnode.yaml"`,
    );
    expect(html).toContain("2.0 KiB");
    expect(html).toContain("read-only");
    expect(html).toContain("name: &lt;Coa&gt;"); // the file's text, escaped
    expect(html).not.toContain("github.com");
  });

  it("names a library pack's draft and a rollback to the version", () => {
    const html = renderToStaticMarkup(
      <VersionDetail
        version={version({
          origin: "pack",
          source: "ui",
          base_sha: null,
          draft: {
            id: DRAFT_ID,
            title: "Update python",
            status: "published",
            pack: { kind: "update", pack: "python", version: "1.2.0" },
          },
          rolled_back: { by: "owner@example.com", at: "2026-11-02T10:00:00+00:00" },
        })}
        home={OWN_REPO}
        files={[]}
        file={null}
      />,
    );
    expect(html).toContain("Library pack");
    expect(html).toContain("update python 1.2.0");
    expect(html).toContain("Rolled back to");
    expect(html).not.toContain("/commit/");
  });

  it("says when its files are not in the store, and that a binary file has no text", () => {
    const missing = renderToStaticMarkup(
      <VersionDetail
        version={version()}
        home={OWN_REPO}
        files={null}
        filesNote="before the store"
        file={null}
      />,
    );
    expect(missing).toContain("before the store");
    const binary = renderToStaticMarkup(
      <VersionDetail
        version={version()}
        home={OWN_REPO}
        files={[{ path: "logo.png", blob: "b", mode: "100644", size: 9 }]}
        file={{ path: "logo.png", text: null }}
      />,
    );
    expect(binary).toContain("A binary file");
  });
});

describe("two versions compared", () => {
  const diff: VersionDiff = {
    version: { id: FROM_DRAFT.id, ref: DRAFT_ID, source: "ui", status: "live" },
    against: { id: "11111111-2222-4333-8444-555555555555", ref: SHA, source: "github", status: "superseded" },
    summary: { added: 1, removed: 0, changed: 0 },
    files: [
      {
        path: "nodes/web/node.yaml",
        status: "added",
        old: null,
        new: { blob: "b2", mode: "100644", size: 30 },
        binary: false,
        truncated: false,
        diff: "--- /dev/null\n+++ b/nodes/web/node.yaml\n@@ -0,0 +1 @@\n+kind: team\n",
      },
    ],
    semantic: {
      nodes: { added: ["team-web"], removed: [], changed: [] },
      tenant: [],
      assets: {},
      steps_changed: false,
    },
  };

  it("shows what changes in the tree, then the file diff", () => {
    const html = renderToStaticMarkup(<VersionCompare diff={diff} />);
    expect(html).toContain("5f0c2a9e");
    expect(html).toContain("0123456");
    expect(html).toContain("1 added, 0 changed, 0 removed");
    expect(html).toContain("Nodes added: team-web");
    expect(html).toContain("+kind: team");
  });

  it("shows only the files when a version did not validate, and the first version against nothing", () => {
    const html = renderToStaticMarkup(<VersionCompare diff={{ ...diff, against: null, semantic: null }} />);
    expect(html).toContain("did not pass validation");
    expect(html).toContain("nothing before it");
    expect(html).toContain("+kind: team");
  });
});
