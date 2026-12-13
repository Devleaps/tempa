import { afterEach, describe, expect, it, vi } from "vitest";
import { devToken } from "./env";

describe("the development token (TEMPA-129, threat model T-WEB-4)", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("is used in development", () => {
    vi.stubEnv("NODE_ENV", "development");
    vi.stubEnv("TEMPA_WEB_DEV_TOKEN", "dev-token");
    expect(devToken()).toBe("dev-token");
  });

  it("is never used by a production build, whatever the environment says", () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("TEMPA_WEB_DEV_TOKEN", "dev-token");
    expect(devToken()).toBeNull();
  });
});
