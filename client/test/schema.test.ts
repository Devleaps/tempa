import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import type { Decision, Profile, TempaEvent } from "../src/generated/index.js";

function example<T>(name: string): T {
  return JSON.parse(
    readFileSync(new URL(`../../schema/examples/${name}.json`, import.meta.url), "utf8"),
  ) as T;
}

describe("generated schema types", () => {
  it("type the shared examples", () => {
    const profile = example<Profile>("profile");
    const event = example<TempaEvent>("event");
    const decision = example<Decision>("decision");
    expect(profile.policies.default_decision).toBe("ask");
    expect(event.type).toBe("tool.pre");
    expect(decision.policy_ids).toContain("universal/git");
  });
});
