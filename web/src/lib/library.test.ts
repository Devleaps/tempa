import { describe, expect, it } from "vitest";
import type {
  LibraryMcpTemplate,
  LibraryPackSummary,
  PackSubscription,
  SubscriptionPreview,
} from "./api-types";
import {
  checkMcpValues,
  contentSummary,
  currentSubscription,
  filterPacks,
  fillUrl,
  kindsOf,
  previewFormat,
  previewRows,
  publisherLabel,
  publisherOptions,
  settingText,
  splitFrontmatter,
  versionChoices,
  NO_FILTER,
  type LibraryFilter,
} from "./library";

function pack(over: Partial<LibraryPackSummary> = {}): LibraryPackSummary {
  return {
    id: "web-basics",
    name: "Web basics",
    description: "A web standard and a guardrail",
    publisher: "tempa",
    visibility: "public",
    latest: "1.1.0",
    contents: { standards: ["web-style"], policies: ["web_guard"], skills: [] },
    updated_at: "2026-11-01T10:00:00+00:00",
    versions: [
      {
        version: "1.2.0",
        published_at: "",
        installable: false,
        yanked: { at: "", reason: "broken" },
        changes: [],
      },
      { version: "1.1.0", published_at: "", installable: true, yanked: null, changes: ["Add a skill"] },
      { version: "1.0.0", published_at: "", installable: true, yanked: null, changes: ["First release"] },
    ],
    ...over,
  };
}

function sub(over: Partial<PackSubscription> = {}): PackSubscription {
  return {
    id: "s1",
    pack: "web-basics",
    node: "team-platform",
    version: "1.0.0",
    status: "active",
    proposals: true,
    draft: null,
    proposal: null,
    created_by: "owner@acme.example",
    created_at: "2026-11-01T10:00:00+00:00",
    updated_at: "2026-11-01T10:00:00+00:00",
    name: "Web basics",
    publisher: "tempa",
    latest: "1.1.0",
    update_available: true,
    yanked: null,
    warning: null,
    ...over,
  };
}

const partner = { id: "devleaps", name: "Devleaps" };
const packs = [
  pack(),
  pack({
    id: "dl-python",
    name: "Python the Devleaps way",
    description: "uv and FastAPI",
    publisher: "devleaps",
    from_partner: partner,
    visibility: "partner_clients",
    contents: { skills: ["py-tdd"] },
  }),
  pack({
    id: "acme-own",
    name: "Acme own",
    publisher: "acme",
    visibility: "private",
    contents: { mcp: ["x"] },
  }),
];

describe("the library catalogue (TEMPA-121)", () => {
  it("names the kinds of assets a pack holds", () => {
    expect(kindsOf(packs[0]!.contents)).toEqual(["standards", "policies"]);
    expect(kindsOf(undefined)).toEqual([]);
    expect(contentSummary({ standards: ["a", "b"], policies: ["p"], mcp: ["m"] })).toBe(
      "2 standards, 1 policy bundle, 1 MCP template",
    );
    expect(contentSummary({})).toBe("No assets");
  });

  it("labels the publisher: the installation, the partner, the tenant itself", () => {
    expect(publisherLabel(packs[0]!, "acme")).toBe("Tempa");
    expect(publisherLabel(packs[1]!, "acme")).toBe("from Devleaps");
    expect(publisherLabel(packs[2]!, "acme")).toBe("Yours");
    expect(publisherLabel(pack({ publisher: "other" }), "acme")).toBe("other");
    expect(publisherOptions(packs, "acme")).toEqual([
      { value: "tempa", label: "Tempa" },
      { value: "devleaps", label: "from Devleaps" },
      { value: "acme", label: "Yours" },
    ]);
  });

  it("filters by search, publisher, kind and subscription", () => {
    const subs = [sub(), sub({ id: "s2", pack: "acme-own", status: "ended" })];
    const ids = (filter: Partial<LibraryFilter>) =>
      filterPacks(packs, subs, { ...NO_FILTER, ...filter }).map((p) => p.id);
    expect(ids({})).toEqual(["web-basics", "dl-python", "acme-own"]);
    expect(ids({ q: "FASTAPI" })).toEqual(["dl-python"]);
    expect(ids({ q: "web_guard" })).toEqual(["web-basics"]); // an asset's name
    expect(ids({ publisher: "devleaps" })).toEqual(["dl-python"]);
    expect(ids({ kind: "skills" })).toEqual(["dl-python"]);
    // An ended subscription is no subscription.
    expect(ids({ subscribed: "yes" })).toEqual(["web-basics"]);
    expect(ids({ subscribed: "no" })).toEqual(["dl-python", "acme-own"]);
  });

  it("finds a pack's current subscription", () => {
    expect(currentSubscription("web-basics", [sub({ status: "ended" })])).toBeNull();
    expect(currentSubscription("web-basics", [sub({ status: "pending" })])?.status).toBe("pending");
  });

  it("offers latest and the installable versions to pin, yanked ones not", () => {
    expect(versionChoices(packs[0]!)).toEqual([
      { value: "latest", label: "Latest (1.1.0), updates come as proposals" },
      { value: "1.1.0", label: "1.1.0" },
      { value: "1.0.0", label: "1.0.0" },
    ]);
  });
});

describe("file previews", () => {
  it("renders Markdown and shows everything else as code", () => {
    expect(previewFormat("skills/s/SKILL.md")).toBe("markdown");
    expect(previewFormat("policies/p/guard.rego")).toBe("code");
    expect(previewFormat("mcp/m.yaml")).toBe("code");
  });

  it("keeps the frontmatter apart from the body", () => {
    expect(splitFrontmatter("---\ndescription: X\n---\n# Title\n")).toEqual({
      frontmatter: "description: X",
      body: "# Title\n",
    });
    expect(splitFrontmatter("# No frontmatter")).toEqual({ frontmatter: null, body: "# No frontmatter" });
    expect(splitFrontmatter("---\nopen: true\n")).toEqual({ frontmatter: null, body: "---\nopen: true\n" });
  });
});

describe("MCP template values", () => {
  const template: LibraryMcpTemplate = {
    name: "status-page",
    description: "Status page",
    path: "mcp/status-page.yaml",
    files: ["mcp/status-page.yaml"],
    format: "yaml",
    url: "https://{{status_host}}/{{team}}/mcp",
    auth: "none",
    tools: null,
    placeholders: [
      { name: "status_host", description: "Host", example: "status.example.com", required: true },
      { name: "team", description: "Team", example: null, required: true },
    ],
    credential: null,
  };

  it("leaves an empty template out unless the defaults need it", () => {
    expect(checkMcpValues([template], {}, [])).toEqual({ errors: {}, body: {}, filled: [] });
    const needed = checkMcpValues([template], {}, ["status-page"]);
    expect(needed.errors).toEqual({ "status-page.status_host": "Required", "status-page.team": "Required" });
  });

  it("needs every placeholder once one is given, with safe characters only", () => {
    const partial = checkMcpValues(
      [template],
      { "status-page": { status_host: " status.acme.example " } },
      [],
    );
    expect(partial.errors).toEqual({ "status-page.team": "Required" });
    expect(partial.body).toEqual({});
    const bad = checkMcpValues([template], { "status-page": { status_host: "a/b?c", team: "web" } }, []);
    expect(bad.errors["status-page.status_host"]).toMatch(/letters, digits/);
    const good = checkMcpValues(
      [template],
      { "status-page": { status_host: "status.acme.example", team: "web" } },
      [],
    );
    expect(good).toEqual({
      errors: {},
      body: { "status-page": { status_host: "status.acme.example", team: "web" } },
      filled: ["status-page"],
    });
  });

  it("shows the URL as it will be", () => {
    expect(fillUrl(template.url!, { status_host: "status.acme.example" })).toBe(
      "https://status.acme.example/{{team}}/mcp",
    );
  });
});

describe("the subscription preview", () => {
  it("writes a setting in one line, as in a node.yaml", () => {
    expect(settingText({ mode: "extendable", add: ["a", "b"] })).toBe("{mode: extendable, add: [a, b]}");
    expect(settingText({ deny: ["Bash(npm publish:*)"] })).toBe('{deny: ["Bash(npm publish:*)"]}');
    expect(settingText(undefined)).toBe("");
    expect(settingText(true)).toBe("true");
  });

  it("lists the changed settings with where they come from", () => {
    const preview: SubscriptionPreview = {
      pack: "web-basics",
      version: "1.0.0",
      node: "opco-nl",
      node_file: "nodes/opco-nl/node.yaml",
      settings: {
        before: { standards: { mode: "extendable", add: ["security-basics"] } },
        after: {
          standards: { mode: "extendable", add: ["security-basics", "web-style"] },
          policies: { mode: "locked", bundles: ["web_guard"] },
        },
      },
      adopted: ["policies"],
      kept: ["standards"],
      changed: ["policies", "standards"],
      assets: {
        standards: ["web-style"],
        skills: [],
        commands: [],
        agents: [],
        policies: ["web_guard"],
        mcp: [],
      },
      skipped_mcp: [],
      files: { changed: [], removed: [] },
    };
    expect(previewRows(preview)).toEqual([
      { key: "policies", before: null, after: "{mode: locked, bundles: [web_guard]}", note: "adopted" },
      {
        key: "standards",
        before: "{mode: extendable, add: [security-basics]}",
        after: "{mode: extendable, add: [security-basics, web-style]}",
        note: "kept",
      },
    ]);
  });
});
