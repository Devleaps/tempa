import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { MyDecision } from "@/lib/api-types";
import { DecisionsTable } from "./my-decisions-view";

const DECISION: MyDecision = {
  id: "d1",
  at: "2026-11-14T10:00:00+00:00",
  tool: "Bash",
  decision: "deny",
  policy_ids: ["python_uv"],
  node: "team-platform",
  team: "team-platform",
  harness: "claude-code",
  session: "s1",
  exception: true,
  reason: "Your team's python_uv policy denied this call.",
  policy_reason: "uv pip is not allowed; use <uv add>",
  request: null,
};

function render(decisions: MyDecision[]): string {
  return renderToStaticMarkup(<DecisionsTable decisions={decisions} onAsk={() => undefined} />);
}

describe("My decisions (TEMPA-259)", () => {
  it("shows the policy's own reason, escaped, under why in words", () => {
    const html = render([DECISION]);
    expect(html).toContain("python_uv policy denied this call.");
    expect(html).toContain("uv pip is not allowed; use &lt;uv add&gt;");
    expect(html).toContain("Ask for an exception");
  });

  it("shows no policy reason for a decision an older CLI logged", () => {
    const html = render([{ ...DECISION, policy_reason: null }]);
    expect(html).toContain("python_uv");
    expect(html).not.toContain("uv pip");
  });
});
