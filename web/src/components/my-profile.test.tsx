import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { MyDecision } from "@/lib/api-types";
import { RecentDecisions } from "./my-profile";

const decision: MyDecision = {
  id: "d1",
  at: "2026-11-14T10:00:00+00:00",
  tool: "Bash",
  decision: "deny",
  policy_ids: ["python_uv"],
  node: "team-a",
  team: "team-a",
  harness: "claude-code",
  session: "s1",
  exception: true,
  reason: "Your team's python_uv policy denied this call.",
  request: null,
};

describe("My profile's recent decisions (TEMPA-258)", () => {
  it("shows why each call was denied, with the policy it came from", () => {
    const html = renderToStaticMarkup(<RecentDecisions decisions={[decision]} />);
    expect(html).toContain("Your team&#x27;s python_uv policy denied this call.");
    expect(html).toContain("python_uv");
    expect(html).toContain('href="/me/decisions"');
  });

  it("still lists a decision from an API without the reason", () => {
    const older: MyDecision = { ...decision, reason: undefined };
    const html = renderToStaticMarkup(<RecentDecisions decisions={[older]} />);
    expect(html).toContain("python_uv");
  });

  it("says so when nothing was denied", () => {
    expect(renderToStaticMarkup(<RecentDecisions decisions={[]} />)).toContain("Nothing denied");
  });
});
