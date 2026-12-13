import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { APPLY_ACTION } from "@/lib/home";
import { WHY_HUB, WHY_PAGES, whyPage } from "@/lib/positioning";
import { PositioningView } from "./positioning";

// The core on its own: no module's public pages, whatever the overlay brought into this build.
vi.mock("@/generated/module-pages", () => ({ MODULE_PUBLIC_PAGES: [] }));

const ACTION = APPLY_ACTION;

describe("PositioningView (TEMPA-103)", () => {
  it("renders each page with one h1 and headings in order", () => {
    for (const page of [WHY_HUB, ...WHY_PAGES]) {
      const html = renderToStaticMarkup(<PositioningView page={page} action={ACTION} />);
      expect(html.match(/<h1/g), page.slug).toHaveLength(1);
      const levels = [...html.matchAll(/<h([1-6])/g)].map((m) => Number(m[1]));
      levels.forEach((level, i) => {
        if (i > 0) expect(level - levels[i - 1]!, page.slug).toBeLessThanOrEqual(1);
      });
    }
  });

  it("renders the comparison as a table with a caption and row headers", () => {
    const html = renderToStaticMarkup(<PositioningView page={whyPage("vendor-settings")!} action={ACTION} />);
    expect(html).toContain("<caption");
    expect(html.match(/scope="row"/g)).toHaveLength(whyPage("vendor-settings")!.comparison!.rows.length);
    expect(html).toContain('scope="col"');
  });

  it("links to the other pages and the call to action", () => {
    const html = renderToStaticMarkup(<PositioningView page={whyPage("eu")!} action={ACTION} />);
    expect(html).toContain('href="/why"');
    expect(html).toContain('href="/why/security"');
    expect(html).not.toContain('href="/why/eu"');
    expect(html).toContain('href="/contact?kind=demo"');
    expect(html).not.toContain('href="/pricing"'); // pricing is not public for now
  });
});
