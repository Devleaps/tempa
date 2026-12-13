import { readFileSync, readdirSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { DOC_PAGES, DOC_PATHS, docHref, docPage, parseDoc, stripComments } from "./docs";
import { docsDir, readDoc } from "./docs-source";

const REPO = new URL("../../../", import.meta.url);

describe("the public docs allowlist (TEMPA-104)", () => {
  it("serves install, config, policies and MCP, each with its own slug and file", () => {
    for (const slug of [
      "install",
      "config",
      "policies",
      "when-tempa-says-no",
      "mcp-proxy",
      "mcp-server",
      "mcp-clients",
    ]) {
      expect(docPage(slug), slug).toBeDefined();
    }
    expect(new Set(DOC_PAGES.map((p) => p.slug)).size).toBe(DOC_PAGES.length);
    expect(new Set(DOC_PAGES.map((p) => p.file)).size).toBe(DOC_PAGES.length);
    expect(DOC_PATHS[0]).toBe("/docs");
  });

  it("keeps internal docs out", () => {
    const files = DOC_PAGES.map((p) => p.file);
    for (const internal of [
      "operations.md",
      "auth.md",
      "telemetry.md",
      "mcp.md",
      "web.md",
      "demo.md",
      "onboarding.md",
    ]) {
      expect(files, internal).not.toContain(internal);
    }
    expect(docPage("operations")).toBeUndefined();
    expect(docPage("../SECURITY")).toBeUndefined();
  });

  it("names only plain files in docs/, and every one exists with a title", async () => {
    const present = new Set(readdirSync(docsDir()));
    for (const page of DOC_PAGES) {
      expect(page.file, page.slug).toMatch(/^[\w-]+\.md$/);
      expect(present.has(page.file), page.file).toBe(true);
      const source = await readDoc(page);
      expect(source, page.file).not.toBeNull();
      const doc = parseDoc(source!);
      expect(doc.headings[0]?.level, page.file).toBe(1);
      expect(doc.description.length, page.file).toBeGreaterThan(0);
    }
  });

  it("keeps release internals off the public install page (TEMPA-265)", async () => {
    const source = await readDoc(docPage("install")!);
    const shown = stripComments(source!);
    expect(shown).not.toContain("gh api");
    expect(shown).not.toMatch(/users\//);
    expect(shown).not.toMatch(/plugin-release`|rulesets|TEMPA_PLUGIN_REPOS_TOKEN|TEMPA_PLUGIN_APP/);
  });

  it("puts exactly the allowlisted docs into the image", () => {
    const ignore = readFileSync(new URL(".dockerignore", REPO), "utf8").split("\n");
    expect(ignore).toContain("docs/**");
    const allowed = ignore
      .filter((line) => line.startsWith("!docs/"))
      .map((line) => line.slice("!docs/".length));
    expect(allowed.sort()).toEqual(DOC_PAGES.map((p) => p.file).sort());
  });
});

describe("links in the docs", () => {
  it("rewrites links between public pages and keeps web links and anchors", () => {
    expect(docHref("cli.md#tempa-setup")).toBe("/docs/cli#tempa-setup");
    expect(docHref("./policies.md")).toBe("/docs/policies");
    expect(docHref("#several-tenants")).toBe("#several-tenants");
    expect(docHref("https://example.com/x")).toBe("https://example.com/x");
    expect(docHref("mailto:security@example.com")).toBe("mailto:security@example.com");
  });

  it("shows links to internal pages and repository files as text", () => {
    expect(docHref("operations.md#the-github-app-tempa-080")).toBeNull();
    expect(docHref("spikes/claude-code-hooks-otel.md")).toBeNull();
    expect(docHref("../api/policy/NOTICE.md")).toBeNull();
    expect(docHref("/etc/passwd")).toBeNull();
    expect(docHref(null)).toBeNull();
  });
});

describe("parseDoc", () => {
  it("gives headings GitHub-style ids, deduplicated, and drops HTML comments", () => {
    const doc = parseDoc(
      "# Title\n\n<!-- a note\nfor maintainers -->\nFirst words.\n\n## Codex\n\n## Codex\n",
    );
    expect(doc.headings.map((h) => h.id)).toEqual(["title", "codex", "codex-1"]);
    expect(doc.description).toBe("First words.");
    expect(stripComments("a <!-- b --> c")).toBe("a  c");
  });
});
