import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type {
  LibraryAssets,
  LibraryMcpTemplate,
  LibraryPackSummary,
  LibraryPackVersion,
  PackSubscription,
  SubscriptionPreview,
} from "@/lib/api-types";
import {
  AssetList,
  DefaultsList,
  FilePreview,
  McpValuesFields,
  PackGrid,
  SubscriptionPreviewView,
  SubscriptionSummary,
  VersionList,
} from "./library-tables";

const noop = () => undefined;

const pack: LibraryPackSummary = {
  id: "web-basics",
  name: "Web basics",
  description: "A web standard and a guardrail",
  publisher: "tempa",
  visibility: "public",
  latest: "1.1.0",
  contents: { standards: ["web-style"], policies: ["web_guard"] },
  updated_at: "2026-11-01T10:00:00+00:00",
  versions: [
    {
      version: "1.2.0",
      published_at: "2026-11-01T10:00:00+00:00",
      installable: false,
      yanked: { at: "2026-11-01T11:00:00+00:00", reason: "breaks the build" },
      changes: ["Too eager"],
    },
    {
      version: "1.1.0",
      published_at: "2026-10-20T10:00:00+00:00",
      installable: true,
      yanked: null,
      changes: ["Add the guardrail"],
    },
  ],
};

const partnerPack: LibraryPackSummary = {
  ...pack,
  id: "dl-python",
  name: "Python the partner way",
  publisher: "devleaps",
  from_partner: { id: "devleaps", name: "Devleaps" },
  visibility: "partner_clients",
  contents: { skills: ["py-tdd"] },
};

const sub: PackSubscription = {
  id: "s1",
  pack: "web-basics",
  node: "team-platform",
  version: "1.1.0",
  status: "active",
  proposals: true,
  draft: null,
  proposal: { version: "1.2.0", draft: { id: "d2", title: "Update", status: "open" } },
  created_by: "owner@acme.example",
  created_at: "2026-11-01T10:00:00+00:00",
  updated_at: "2026-11-01T10:00:00+00:00",
  name: "Web basics",
  publisher: "tempa",
  latest: "1.2.0",
  update_available: true,
  yanked: null,
  warning: null,
};

const template: LibraryMcpTemplate = {
  name: "status-page",
  description: "Incidents of the status page",
  path: "mcp/status-page.yaml",
  files: ["mcp/status-page.yaml"],
  format: "yaml",
  url: "https://{{status_host}}/mcp",
  auth: "none",
  tools: null,
  placeholders: [
    {
      name: "status_host",
      description: "Your status page host",
      example: "status.example.com",
      required: true,
    },
  ],
  credential: { description: "An API token." },
};

describe("the library catalogue (TEMPA-121)", () => {
  it("shows each pack's publisher, latest version, kinds and subscription", () => {
    const html = renderToStaticMarkup(
      <PackGrid
        packs={[pack, partnerPack]}
        subscriptions={{ "web-basics": sub }}
        tenant="acme"
        onOpen={noop}
      />,
    );
    expect(html).toContain('aria-label="Open Web basics"');
    expect(html).toContain("Tempa");
    expect(html).toContain("from Devleaps");
    expect(html).toContain("1.1.0");
    expect(html).toContain("1 standards");
    expect(html).toContain("1 policy bundles");
    expect(html).toContain("subscribed 1.1.0 on team-platform");
    expect(
      renderToStaticMarkup(<PackGrid packs={[]} subscriptions={{}} tenant="acme" onOpen={noop} />),
    ).toContain("No packs match");
  });
});

describe("the pack detail", () => {
  it("lists versions with their changes and marks a yanked one", () => {
    const html = renderToStaticMarkup(<VersionList pack={pack} selected="1.1.0" onSelect={noop} />);
    expect(html).toContain("Yanked: breaks the build. Not installable.");
    expect(html).toContain("Add the guardrail");
    expect(html).toContain("latest");
    expect(html).toContain('aria-label="Show the contents of 1.2.0"');
  });

  it("lists the assets per kind with a preview button per file", () => {
    const assets: LibraryAssets["assets"] = {
      standards: [
        {
          name: "web-style",
          description: "How we write web front ends",
          path: "standards/web-style.md",
          files: ["standards/web-style.md"],
          format: "markdown",
        },
      ],
      skills: [],
      commands: [],
      agents: [],
      policies: [],
      mcp: [template],
    };
    const html = renderToStaticMarkup(<AssetList assets={assets} selected={null} onPreview={noop} />);
    expect(html).toContain("Standards");
    expect(html).toContain("MCP templates");
    expect(html).toContain('aria-label="Preview standards/web-style.md"');
    expect(html).toContain("fill in: status_host");
    expect(html).not.toContain("Skills");
  });

  it("renders Markdown as elements and everything else as code", () => {
    const markdown = renderToStaticMarkup(
      <FilePreview
        file={{
          pack: "web-basics",
          version: "1.1.0",
          path: "standards/web-style.md",
          blob: "sha256:x",
          mode: "100644",
          size: 10,
          binary: false,
          content: "---\ndescription: X\n---\n# Web style\n\n<script>alert(1)</script>\n",
        }}
      />,
    );
    expect(markdown).toContain("<span>Web style</span></h3>");
    expect(markdown).toContain("&lt;script&gt;");
    expect(markdown).toContain("description: X");
    expect(markdown).not.toContain("<script>");
    const rego = renderToStaticMarkup(
      <FilePreview
        file={{
          pack: "web-basics",
          version: "1.1.0",
          path: "policies/web_guard/guard.rego",
          blob: "sha256:y",
          mode: "100644",
          size: 10,
          binary: false,
          content: "package web_guard\n",
        }}
      />,
    );
    expect(rego).toContain("<pre");
    expect(rego).toContain("package web_guard");
  });

  it("shows the default settings the pack suggests", () => {
    const version = {
      defaults: { settings: { policies: { mode: "locked", bundles: ["web_guard"] } } },
    } as unknown as LibraryPackVersion;
    expect(renderToStaticMarkup(<DefaultsList version={version} />)).toContain(
      "{mode: locked, bundles: [web_guard]}",
    );
    expect(
      renderToStaticMarkup(<DefaultsList version={{ defaults: null } as LibraryPackVersion} />),
    ).toContain("suggests no settings");
  });

  it("shows a subscription with its open proposal and the actions an editor may take", () => {
    const editor = renderToStaticMarkup(
      <SubscriptionSummary sub={sub} canEdit onUnsubscribe={noop} onPropose={noop} />,
    );
    expect(editor).toContain('href="/config/drafts/d2"');
    expect(editor).toContain("Review the update");
    expect(editor).toContain("Unsubscribe");
    expect(editor).not.toContain("Propose 1.2.0 now"); // a proposal is open already
    const reader = renderToStaticMarkup(<SubscriptionSummary sub={sub} canEdit={false} />);
    expect(reader).not.toContain("Unsubscribe");
    const behind = renderToStaticMarkup(
      <SubscriptionSummary sub={{ ...sub, proposal: null }} canEdit onPropose={noop} />,
    );
    expect(behind).toContain("Propose 1.2.0 now");
  });
});

describe("adding a pack to a node", () => {
  it("asks for each placeholder, marks errors and names the credential", () => {
    const html = renderToStaticMarkup(
      <McpValuesFields
        templates={[template]}
        values={{ "status-page": { status_host: "status.acme.example" } }}
        errors={{ "status-page.status_host": "Required" }}
        needed={["status-page"]}
        onChange={noop}
      />,
    );
    expect(html).toContain("required: the default settings use it");
    expect(html).toContain('aria-invalid="true"');
    expect(html).toContain("https://status.acme.example/mcp");
    expect(html).toContain('placeholder="status.example.com"');
    expect(html).toContain("mcp_credential:status-page");
    const optional = renderToStaticMarkup(
      <McpValuesFields templates={[template]} values={{}} errors={{}} needed={[]} onChange={noop} />,
    );
    expect(optional).toContain("(optional)");
    expect(optional).toContain("Leave it empty");
  });

  it("previews what changes before the draft is made", () => {
    const preview: SubscriptionPreview = {
      pack: "web-basics",
      version: "1.1.0",
      node: "opco-nl",
      node_file: "nodes/opco-nl/node.yaml",
      settings: { before: {}, after: { policies: { mode: "locked", bundles: ["web_guard"] } } },
      adopted: ["policies"],
      kept: [],
      changed: ["policies"],
      assets: { standards: [], skills: [], commands: [], agents: [], policies: ["web_guard"], mcp: [] },
      skipped_mcp: ["status-page"],
      files: { changed: ["packs/web-basics/pack.lock", "nodes/opco-nl/node.yaml"], removed: [] },
    };
    const html = renderToStaticMarkup(<SubscriptionPreviewView preview={preview} />);
    expect(html).toContain("the pack&#x27;s default");
    expect(html).toContain("not set");
    expect(html).toContain("2 files to add or change");
    expect(html).toContain("Left out without values");
  });
});
