import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { testContext } from "./helpers.js";

describe("cli", () => {
  it("prints the version", async () => {
    const ctx = testContext();
    expect(await run(["--version"], ctx)).toBe(0);
    expect(ctx.out[0]).toMatch(/\d+\.\d+\.\d+/);
  });

  it("rejects unknown commands", async () => {
    const ctx = testContext();
    expect(await run(["nope"], ctx)).toBe(2);
    expect(ctx.err[0]).toContain("Unknown command");
  });

  it("rejects unknown options", async () => {
    const ctx = testContext();
    expect(await run(["status", "--bogus"], ctx)).toBe(2);
    expect(ctx.err[0]).toContain("Unknown option: --bogus");
  });
});
