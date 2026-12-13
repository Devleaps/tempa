// TEMPA-259: a deny or ask says what to do next (ask for an exception, who decides), and the decision log keeps
// its reason without the parts that can quote the command.
import { describe, expect, it } from "vitest";

import type { Decision } from "../src/generated/index.js";
import { decisionReason } from "../src/harness/claude-code.js";
import { loggedReason, nextStep, waivable } from "../src/hook/when-denied.js";

const WEB = "https://tempa.example.com";

describe("nextStep", () => {
  it("links a waivable deny to Ask for an exception on the tenant's web app and names who decides", () => {
    expect(nextStep(["python_uv"], { webUrl: `${WEB}/`, node: "team-platform" })).toBe(
      `Blocks legitimate work? Ask for an exception at ${WEB}/me/decisions (the Tempa admins of team-platform decide).`,
    );
  });

  it("names who to ask when the web app is not known", () => {
    expect(nextStep(["tempa/default-decision"], { node: "team-platform" })).toBe(
      "Blocks legitimate work? Ask the Tempa admins of team-platform for an exception.",
    );
    expect(nextStep(["universal"], {})).toBe(
      "Blocks legitimate work? Ask your Tempa admins for an exception.",
    );
  });

  it("points a rule no exception can waive at the explainer instead", () => {
    expect(nextStep(["tempa/mcp-allowlist"], { webUrl: WEB, node: "team-platform" })).toBe(
      `Questions? Ask the Tempa admins of team-platform, or read ${WEB}/docs/when-tempa-says-no.`,
    );
    expect(nextStep([], { node: "team-platform" })).toBe("Questions? Ask the Tempa admins of team-platform.");
  });

  it("never links to a web app that is not https", () => {
    expect(nextStep(["universal"], { webUrl: "http://tempa.example.com", node: "n" })).toBe(
      "Blocks legitimate work? Ask the Tempa admins of n for an exception.",
    );
    expect(nextStep(["universal"], { webUrl: "javascript:alert(1)", node: "n" })).not.toContain("javascript");
  });
});

describe("waivable", () => {
  it("is true only when every policy is a bundle or the default decision, as on the server", () => {
    expect(waivable(["python_uv", "universal"])).toBe(true);
    expect(waivable(["tempa/default-decision"])).toBe(true);
    expect(waivable([])).toBe(false);
    expect(waivable(["universal/git"])).toBe(false);
    expect(waivable(["python_uv", "tempa/mcp-allowlist"])).toBe(false);
  });
});

describe("decisionReason with a next step", () => {
  const deny: Decision = {
    decision: "deny",
    reason: "no",
    guidance: null,
    policy_ids: ["x"],
    bundle_version: "v",
  };

  it("puts the next step on its own line after the reason of a deny or ask", () => {
    expect(decisionReason({ ...deny, next_step: "Ask." }, "blocked")).toBe("Tempa (x): no\nAsk.");
    expect(decisionReason({ ...deny, decision: "ask", next_step: "Ask." }, "blocked")).toBe(
      "Tempa (x): no\nAsk.",
    );
  });

  it("leaves an allow and a decision without one as they were", () => {
    expect(decisionReason({ ...deny, decision: "allow", next_step: "Ask." }, "ok")).toBe("Tempa (x): no");
    expect(decisionReason(deny, "blocked")).toBe("Tempa (x): no");
  });
});

describe("loggedReason", () => {
  it("keeps a policy's own words", () => {
    expect(loggedReason("Force pushes are blocked; open a PR instead.")).toBe(
      "Force pushes are blocked; open a PR instead.",
    );
    expect(loggedReason("Sleep duration 120 exceeds maximum 60 seconds")).toBe(
      "Sleep duration 120 exceeds maximum 60 seconds",
    );
  });

  it("drops paths, URLs, e-mail addresses and quoted values, which can quote the command", () => {
    expect(loggedReason("vale paths must be workspace-relative (no ../): /Users/someone/notes.md")).toBe(
      "vale paths must be workspace-relative (no …): …",
    );
    expect(loggedReason("don't fetch https://intranet.example.com/x?token=1 for jan@example.com")).toBe(
      "don't fetch … for …",
    );
    expect(loggedReason(`Package 'leftpad' is only 3 days old, and "x y" and \`z\` too`)).toBe(
      "Package … is only 3 days old, and … and … too",
    );
    expect(loggedReason("C:\\Users\\someone\\x is outside the repo")).toBe("… is outside the repo");
  });

  it("keeps nothing when the reason looks like it holds a secret", () => {
    expect(loggedReason("token ghp_abcdefghijklmnopqrstuvwxyz0123456789 is not allowed")).toBeUndefined();
  });

  it("keeps nothing for an empty reason and at most 200 characters", () => {
    expect(loggedReason(null)).toBeUndefined();
    expect(loggedReason("  ")).toBeUndefined();
    const long = loggedReason("word ".repeat(100));
    expect(long).toHaveLength(200);
    expect(long?.endsWith("…")).toBe(true);
  });
});
