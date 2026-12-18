import { readFileSync, readdirSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { DOC_PAGES } from "@/lib/docs";
import { WHY_HUB, WHY_PAGES, type WhyPage } from "@/lib/positioning";
import { ALPHA_NOTE, HARNESSES, LOCK_DOWN_NOTE, PRODUCT } from "@/lib/product";
import { CLIENT_SIDE_NOTE, SECURITY_MEASURES } from "@/lib/trust";

/**
 * The public pages' claims about harnesses match the code (TEMPA-284): lock-down packs as `tempa lockdown` writes
 * them, alpha where a harness has had less use (each in the README of its own repository), and one list of
 * harnesses on the home
 * page and in the docs index.
 */

const REPO = new URL("../../../", import.meta.url);

/** `HARNESSES` widened, so a filter on a value no harness has today still type-checks. */
const LIST: readonly {
  id: string;
  name: string;
  supported: boolean;
  alpha: boolean;
  lockDown: "pack" | "advisory" | null;
}[] = HARNESSES;

/** `client/src/lockdown/<file>.ts` per harness id; the file names follow `tempa lockdown <name>`. */
const LOCKDOWN_FILE_IDS: Record<string, string> = { gemini: "gemini-cli", claude: "claude-code" };

function packsInTheClient(): string[] {
  return readdirSync(new URL("client/src/lockdown/", REPO))
    .filter((file) => file.endsWith(".ts") && !file.endsWith(".test.ts"))
    .map((file) => file.replace(/\.ts$/, ""))
    .map((name) => LOCKDOWN_FILE_IDS[name] ?? name)
    .sort();
}

function advisoryInTheMatrix(): string[] {
  const matrix = JSON.parse(readFileSync(new URL("api/tempa_api/harnesses.json", REPO), "utf8")) as {
    harnesses: { id: string; capabilities: { lock_down?: { rule?: string } } }[];
  };
  return matrix.harnesses
    .filter((h) => h.capabilities.lock_down?.rule === "lock-down-advisory")
    .map((h) => h.id)
    .sort();
}

function whyTexts(page: WhyPage): string[] {
  return [
    page.lead,
    ...page.sections.flatMap((s) => [
      ...(s.paragraphs ?? []),
      ...(s.points ?? []).flatMap((p) => [p.title, p.body]),
    ]),
    ...(page.comparison ? page.comparison.rows.flat() : []),
  ];
}

/** Every public sentence that can talk about lock-down packs. */
function publicSentences(): string[] {
  const texts = [
    ...SECURITY_MEASURES.map((m) => m.body),
    CLIENT_SIDE_NOTE,
    ...[WHY_HUB, ...WHY_PAGES].flatMap(whyTexts),
    ...DOC_PAGES.map((p) => p.summary),
    PRODUCT.description,
  ];
  return texts.flatMap((text) => text.split(/(?<=[.:;])\s+/));
}

describe("lock-down packs on the public pages (TEMPA-284)", () => {
  it("knows which harnesses have a pack from the client, and which are advisory from the matrix", () => {
    const packs = LIST.filter((h) => h.lockDown !== null).map((h) => h.id);
    expect(packs.sort(), "set lockDown in web/src/lib/product.ts HARNESSES").toEqual(packsInTheClient());
    const advisory = LIST.filter((h) => h.lockDown === "advisory").map((h) => h.id);
    expect(advisory.sort()).toEqual(advisoryInTheMatrix().filter((id) => packs.includes(id)));
  });

  it("names a pack only for a harness that has one, and says advisory where it is", () => {
    const without = LIST.filter((h) => h.lockDown === null).map((h) => h.name);
    const advisory = LIST.filter((h) => h.lockDown === "advisory").map((h) => h.name);
    const lockDown = publicSentences().filter((s) => /lock-down|lock down/i.test(s));
    expect(lockDown.length).toBeGreaterThan(0);
    for (const sentence of lockDown) {
      for (const name of without) {
        if (sentence.includes(name)) expect(sentence).toMatch(/no lock-down pack/);
      }
      for (const name of advisory) {
        if (sentence.includes(name)) expect(sentence).toMatch(/advisory/);
      }
    }
  });

  it("builds the note from the harness list", () => {
    for (const h of LIST.filter((h) => h.lockDown !== null)) expect(LOCK_DOWN_NOTE).toContain(h.name);
    expect(LOCK_DOWN_NOTE).toMatch(/advisory/);
    expect(CLIENT_SIDE_NOTE).toContain(LOCK_DOWN_NOTE);
    // Claude Code's pack since TEMPA-287: managed settings, claimed no more strongly than Codex's or Copilot's.
    expect(LOCK_DOWN_NOTE).toContain(
      "Lock-down packs for your device management make Tempa's hooks mandatory in Claude Code, Codex and GitHub Copilot.",
    );
    expect(LOCK_DOWN_NOTE).not.toMatch(/no lock-down pack/);
  });
});

// The home page is a module's (the cloud module): its own tests check it names these harnesses the same way.
describe("harnesses in the docs index (TEMPA-284, TEMPA-268)", () => {
  const supported = LIST.filter((h) => h.supported).map((h) => h.name);

  it("names every supported harness in the docs index's install and hooks summaries", () => {
    // mcp-clients lists the AI clients of Tempa's own MCP server, not the harnesses.
    for (const slug of ["install", "hooks"]) {
      const summary = DOC_PAGES.find((p) => p.slug === slug)!.summary;
      for (const name of supported) expect(summary, slug).toContain(name);
    }
    for (const name of supported) expect(PRODUCT.description).toContain(name);
  });

  it("marks Codex, Gemini CLI and Antigravity as alpha, with no access to ask for", () => {
    const alpha = LIST.filter((h) => h.alpha).map((h) => h.id);
    expect(alpha.sort()).toEqual(["antigravity", "codex", "gemini-cli"]);
    expect(ALPHA_NOTE).toMatch(/ in alpha: /);
    expect(ALPHA_NOTE).not.toMatch(/access|Devleaps|private/);
    const install = DOC_PAGES.find((p) => p.slug === "install")!.summary;
    expect(install).toMatch(/ in alpha;/);
  });

  it("says the same in the install guide", () => {
    const install = readFileSync(new URL("docs/install.md", REPO), "utf8");
    for (const heading of ["## Codex", "## Gemini CLI", "## Antigravity"]) {
      const section = install.slice(install.indexOf(`\n${heading}\n`) + 1);
      const body = section.slice(heading.length, section.indexOf("\n## ", heading.length));
      expect(body.split("\n").slice(0, 6).join(" "), heading).toMatch(/\balpha\b/i);
    }
  });
});

describe("credentials on the public pages (TEMPA-284)", () => {
  it("never says the credentials stay off the laptop", () => {
    const all = publicSentences().join(" ");
    expect(all).not.toMatch(
      /never handle the credentials|credentials kept off laptops|instead of on developers' machines/,
    );
  });
});
