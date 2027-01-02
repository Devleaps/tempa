import { describe, expect, it } from "vitest";
import { formatBytes, needsPlan, trailHref } from "./decision-trail";

describe("helpers", () => {
  it("formats sizes, links and plan refusals", () => {
    expect(formatBytes(812)).toBe("812 B");
    expect(formatBytes(14_540)).toBe("14.2 KB");
    expect(formatBytes(3_250_000)).toBe("3.1 MB");
    expect(trailHref({ id: "abc" }, "devleaps/shop#45")).toBe(
      "/evidence/decision-trails/trail?id=abc&key=devleaps%2Fshop%2345",
    );
    expect(trailHref({ id: "abc" }, null, "a1b2c3d")).toBe(
      "/evidence/decision-trails/trail?id=abc&commit=a1b2c3d",
    );
    expect(
      needsPlan("The decision trail is part of the Enterprise plan; the Free plan does not include it."),
    ).toBe(true);
    expect(needsPlan("only auditors and platform owners of the whole tenant read decision trails")).toBe(
      false,
    );
  });
});
