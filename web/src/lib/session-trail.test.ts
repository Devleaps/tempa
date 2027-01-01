import { describe, expect, it } from "vitest";
import { gapReason, missingLabel, sessionHref } from "./session-trail";

describe("the words around it", () => {
  it("shows an unknown reason as it came", () => {
    expect(gapReason("some_new_reason")).toBe("some new reason");
    expect(gapReason(null)).toBe("unknown");
  });

  it("lists part numbers and links to the session", () => {
    expect(
      missingLabel([
        [3, 5],
        [9, 9],
      ]),
    ).toBe("3 to 5, 9");
    expect(sessionHref("abc")).toBe("/evidence/decision-trails/session?id=abc");
  });
});
