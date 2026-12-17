import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { harnessGuides, type HarnessGuide } from "@/lib/get-started";
import { CopyButton, copyMessage, copyText } from "./copy-button";
import { GetStartedView } from "./get-started-view";

function render(tenant: string | null = null, guides: HarnessGuide[] = harnessGuides()): string {
  return renderToStaticMarkup(<GetStartedView guides={guides} tenant={tenant} tenantName="Example Corp" />);
}

/** The text of one harness's section. */
function section(html: string, id: string): string {
  const start = html.indexOf(`<section id="${id}"`);
  expect(start, id).toBeGreaterThanOrEqual(0);
  const end = html.indexOf("</section>", start);
  return html.slice(start, end);
}

describe("the Get started page", () => {
  it("has a section per harness with its install and login commands", () => {
    const html = render();
    const expected: Record<string, string[]> = {
      "claude-code": [
        "claude plugin marketplace add Devleaps/tempa-claude-code",
        "claude plugin install tempa@devleaps",
        "/tempa:login",
        "tempa login",
      ],
      copilot: [
        "copilot plugin marketplace add Devleaps/tempa-copilot",
        "copilot plugin install tempa@devleaps",
        "~/.copilot/installed-plugins/devleaps/tempa/bin/tempa-launch login",
      ],
      codex: ["codex plugin marketplace add Devleaps/tempa", "codex plugin add tempa@devleaps", "/hooks"],
      "gemini-cli": [
        "gemini extensions install https://github.com/Devleaps/tempa --ref plugin-release-gemini-cli --consent",
        "node ~/.gemini/extensions/tempa/bin/tempa-launch.mjs login",
      ],
      antigravity: [
        "agy plugin install https://github.com/Devleaps/tempa/tree/plugin-release-antigravity",
        "node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs login",
      ],
    };
    for (const [id, commands] of Object.entries(expected)) {
      const text = section(html, id);
      for (const command of commands) expect(text, `${id}: ${command}`).toContain(command);
      expect(text, id).toContain("tempa status");
      expect(text, id).toContain("tempa doctor");
      expect(text, id).toContain("Node.js 20");
      expect(text, id).toContain("supported");
    }
  });

  it("names the sign-ins the device page offers, e-mail included, and the first session message", () => {
    const html = render();
    expect(html).toContain("a sign-in link Tempa sends to your e-mail");
    expect(html).toContain("Tempa profile for &lt;your team&gt; (Example Corp)");
  });

  it("does not mention private repositories or asking for access", () => {
    const text = section(render(), "copilot");
    expect(text).toContain("Devleaps/tempa-copilot");
    expect(text).not.toContain("ask your Tempa admin for access");
    expect(text).not.toContain("while it is private");
  });

  it("logs in to the current tenant by id when it is not the sign-in's own", () => {
    const html = render("coa");
    expect(section(html, "claude-code")).toContain("/tempa:login --tenant coa");
    expect(section(html, "claude-code")).toContain("tempa login --tenant coa");
    expect(section(html, "codex")).toContain("bin/tempa-launch&quot; login --tenant coa");
    expect(html).toContain("not in the tenant you signed in with");
    expect(render(null)).not.toContain("--tenant");
  });

  it("puts a labelled copy button on every command", () => {
    const html = render();
    const commands = html.match(/<pre[^>]*><code>/g)?.length ?? 0;
    const buttons = html.match(/<button type="button" aria-label="Copy: /g)?.length ?? 0;
    expect(commands).toBeGreaterThan(10);
    expect(buttons).toBe(commands);
    expect(html).toContain('aria-label="Copy: claude plugin install tempa@devleaps"');
  });

  it("promises nothing for a planned harness", () => {
    const planned = { ...harnessGuides()[2]!, supported: false };
    const text = section(render(null, [planned]), "codex");
    expect(text).toContain("planned");
    expect(text).toContain("does not support Codex yet");
    expect(text).not.toContain("codex plugin add");
  });

  it("links the full install guide in the docs", () => {
    const html = render();
    expect(html).toContain('href="/docs/install"');
    expect(html).toContain('href="/docs/install#github-copilot"');
    expect(html).toContain('href="/docs/install#antigravity"');
  });
});

describe("the copy button", () => {
  it("is a real button with a label and a polite live region", () => {
    const html = renderToStaticMarkup(<CopyButton text="tempa status" label="tempa status" />);
    expect(html).toContain('<button type="button" aria-label="Copy: tempa status"');
    expect(html).toContain('role="status" aria-live="polite"');
  });

  it("copies the text and says so", async () => {
    const copied: string[] = [];
    const clipboard = { writeText: async (text: string) => void copied.push(text) };
    expect(await copyText("tempa doctor", clipboard)).toBe(true);
    expect(copied).toEqual(["tempa doctor"]);
    expect(copyMessage("copied")).toBe("Copied to the clipboard");
  });

  it("says when the browser has no clipboard or refuses", async () => {
    expect(await copyText("tempa doctor", undefined)).toBe(false);
    const refusing = { writeText: () => Promise.reject(new Error("denied")) };
    expect(await copyText("tempa doctor", refusing)).toBe(false);
    expect(copyMessage("failed")).toContain("copy it yourself");
    expect(copyMessage("idle")).toBe("");
  });
});
