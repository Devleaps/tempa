import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { overviewTiles } from "@/lib/overview";
import { OverviewTiles } from "./overview-tiles";

describe("OverviewTiles", () => {
  it("renders each group with its tiles as links to the filtered pages", () => {
    const html = renderToStaticMarkup(
      <OverviewTiles
        groups={overviewTiles({
          today: "2026-11-07",
          team: null,
          devices: { stale: 2, behind: 0, can_revoke: true },
          join_requests: { pending: 1 },
          audit: null,
        })}
      />,
    );
    expect(html).toContain("Your teams");
    expect(html).toContain("To decide");
    expect(html).toContain('href="/devices?filter=stale"');
    expect(html).toContain("Stale devices to revoke");
    expect(html).toContain('href="/people#join-requests"');
    expect(html).not.toContain("Audit log");
  });

  it("renders nothing without tiles", () => {
    expect(renderToStaticMarkup(<OverviewTiles groups={[]} />)).toBe("");
  });
});
