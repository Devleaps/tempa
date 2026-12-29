import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  COLLECTED_HREF,
  CONTENT_CLI_NOTE,
  CONTENT_RULE,
  FIELD_GROUPS,
  MACHINE_WIDE_UNTIL_CLI,
  PER_REPO_FROM_CLI,
  PER_PERSON,
  OUTSIDE_TELEMETRY,
  RETENTION_RULES,
  listedKeys,
  planRetention,
} from "@/lib/collected";
import { isPublicPath } from "@/lib/public-paths";
import { SITE_PAGES } from "@/lib/product";
import { TRUST_PAGES } from "@/lib/trust";
import { CollectedView } from "./collected-view";

/**
 * The public page "What Tempa collects" (TEMPA-292). Which fields it lists is checked against the code in
 * api/tests/test_collected_page.py; here: it shows them all, needs no sign-in and reads no tenant's data.
 */

const REPO = new URL("../../../", import.meta.url);
const CONTACT = "https://example.com/contact";

function render(): string {
  return renderToStaticMarkup(<CollectedView contact={CONTACT} />);
}

/** "0.1.7" as "00000.00001.00007", so released versions compare as strings. */
function semver(version: string): string {
  return version
    .split("-")[0]!
    .split(".")
    .map((part) => part.padStart(5, "0"))
    .join(".");
}

function text(html: string): string {
  return html
    .replace(/<[^>]+>/g, " ")
    .replace(/&#x27;/g, "'")
    .replace(/\s+/g, " ");
}

describe("What Tempa collects (TEMPA-292)", () => {
  it("lists every field once, with what it holds", () => {
    const html = render();
    const keys = listedKeys();
    expect(keys.length).toBeGreaterThan(100);
    expect(new Set(keys).size).toBe(keys.length);
    for (const key of keys) expect(html, key).toContain(`>${key}</span>`);
    for (const group of FIELD_GROUPS) expect(text(html)).toContain(group.title);
  });

  it("says what is replaced by a code and what is dropped unless switched on", () => {
    const kept = Object.fromEntries(FIELD_GROUPS.map((g) => [g.id, g.kept]));
    expect(kept).toMatchObject({
      personal: "pseudonymised",
      prompts: "log_prompts",
      tool_details: "log_tool_details",
      raw: "both",
    });
    const page = text(render());
    expect(page).toContain(CONTENT_RULE);
    expect(page).toContain("Replaced by a code");
    expect(page).toContain("Only with log_prompts");
  });

  it("lists the repository as a code and issue titles, links, branches and error messages as tool details (#648)", () => {
    const keysOf = (id: string) => FIELD_GROUPS.find((g) => g.id === id)!.fields.map((f) => f.key);
    expect(keysOf("personal")).toContain("repo");
    expect(keysOf("tool_details")).toEqual(expect.arrayContaining(["title", "url", "branch", "error"]));
    for (const key of ["repo", "title", "url", "branch", "error"]) expect(keysOf("tempa")).not.toContain(key);
    const servers = FIELD_GROUPS.flatMap((g) => g.fields).find((f) => f.key === "mcp_servers")!;
    expect(servers.what).toContain("names only");
    const page = text(render());
    expect(page).toContain("repository addresses are replaced by a code on arrival");
    expect(page).toContain("what Tempa decided, and the key of the issue being worked on.");
  });

  it("says that a field it does not list is dropped, as ingest does (#648)", () => {
    const page = text(render());
    expect(page).toContain("Tempa keeps only the fields below and drops any other field on arrival.");
    expect(page).not.toContain("keeps it as it comes");
  });

  it("names the installation ID among what the main database keeps per device", () => {
    const devices = PER_PERSON.find((p) => p.title === "Devices are listed per person")!;
    expect(devices.body).toContain("installation ID: a random code");
    expect(text(render())).toContain(devices.body);
  });

  it("has one h1 and headings in order", () => {
    const html = render();
    expect(html.match(/<h1/g)).toHaveLength(1);
    const levels = [...html.matchAll(/<h([1-6])/g)].map((m) => Number(m[1]));
    levels.forEach((level, i) => {
      if (i > 0) expect(level - levels[i - 1]!).toBeLessThanOrEqual(1);
    });
  });

  it("shows the retention per plan and the purge as it works today", () => {
    const page = text(render());
    expect(page).toContain("Free: at most 14 days");
    expect(page).toContain("Enterprise: as agreed");
    for (const rule of RETENTION_RULES) expect(page).toContain(rule);
    expect(planRetention({ id: "x", name: "Team", max_days: 90 })).toBe("Team: at most 90 days");
  });

  it("says per-repo capture is released (#631) and that a CLI with #590 still needs an update", () => {
    const cli = JSON.parse(readFileSync(new URL("client/package.json", REPO), "utf8")) as { version: string };
    // The note names a release that is out: the CLI in client/package.json is at least PER_REPO_FROM_CLI.
    expect(semver(cli.version) >= semver(PER_REPO_FROM_CLI), `CLI ${cli.version}`).toBe(true);
    expect(semver(PER_REPO_FROM_CLI) > semver(MACHINE_WIDE_UNTIL_CLI)).toBe(true);
    expect(CONTENT_CLI_NOTE).toContain(`Since tempa CLI ${PER_REPO_FROM_CLI}`);
    expect(CONTENT_CLI_NOTE).toContain(`on tempa CLI ${MACHINE_WIDE_UNTIL_CLI} or earlier should update`);
    expect(CONTENT_CLI_NOTE).toContain("drops them on arrival");
    expect(CONTENT_CLI_NOTE).not.toMatch(/known issue|next CLI release/i);
    expect(text(render())).toContain(CONTENT_CLI_NOTE);
  });

  it("is public, in the footer and the sitemap, and needs no sign-in", () => {
    expect(isPublicPath(COLLECTED_HREF)).toBe(true);
    expect(TRUST_PAGES.map((p) => p.href)).toContain(COLLECTED_HREF);
    expect(SITE_PAGES).toContain(COLLECTED_HREF);
  });

  it("links the other trust pages it is given, and none it is not (a module's come through its slot)", () => {
    expect(render()).not.toContain("See also");
    const html = renderToStaticMarkup(
      <CollectedView
        contact={CONTACT}
        related={[
          { href: "/security", label: "Security" },
          { href: "/terms", label: "Terms" },
        ]}
      />,
    );
    // `text` puts a space where a tag was.
    expect(text(html)).toMatch(/See also Security and Terms \./);
    expect(html).toContain('href="/terms"');
    expect(html).not.toContain('href="/sub-processors"');
  });

  it("reads no tenant's data: no session, no API call, no viewer", () => {
    for (const file of ["web/src/app/privacy/collected/page.tsx", "web/src/components/collected-view.tsx"]) {
      const source = readFileSync(new URL(file, REPO), "utf8");
      expect(source, file).not.toMatch(
        /server-api|getViewer|\bload\(|cookies\(|headers\(|createApiClient|@\/lib\/auth/,
      );
    }
  });

  it("says it plainly: no em dashes, no compliance claims", () => {
    const words = [
      CONTENT_RULE,
      CONTENT_CLI_NOTE,
      ...RETENTION_RULES,
      ...[...PER_PERSON, ...OUTSIDE_TELEMETRY].flatMap((p) => [p.title, p.body]),
      ...FIELD_GROUPS.flatMap((g) => [g.title, g.summary, ...g.fields.map((f) => f.what)]),
    ].join(" ");
    expect(words).not.toMatch(/—|compliant|certified|GDPR-proof/i);
  });
});
