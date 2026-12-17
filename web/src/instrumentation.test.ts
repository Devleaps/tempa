import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { register } from "./instrumentation";
import { bootProblem } from "./lib/boot";

/**
 * TEMPA-236: a production server without a valid session secret used to start, pass its readiness probe (the
 * middleware answers kube-probe on "/" before any cookie is read) and then fail every request. It now refuses
 * to start.
 */

const SECRET = "x".repeat(32);

describe("bootProblem", () => {
  it("refuses a production start without the session secret, or with a short one", () => {
    expect(bootProblem({ NODE_ENV: "production" } as NodeJS.ProcessEnv)).toMatch(/TEMPA_WEB_SESSION_SECRET/);
    expect(
      bootProblem({ NODE_ENV: "production", TEMPA_WEB_SESSION_SECRET: "short" } as NodeJS.ProcessEnv),
    ).toMatch(/at least 32/);
  });

  it("starts in production with a long secret", () => {
    expect(
      bootProblem({ NODE_ENV: "production", TEMPA_WEB_SESSION_SECRET: SECRET } as NodeJS.ProcessEnv),
    ).toBeNull();
  });

  it("does not stop development or the build, which has no secrets", () => {
    expect(bootProblem({ NODE_ENV: "development" } as NodeJS.ProcessEnv)).toBeNull();
    expect(
      bootProblem({ NODE_ENV: "production", NEXT_PHASE: "phase-production-build" } as NodeJS.ProcessEnv),
    ).toBeNull();
  });
});

describe("register", () => {
  const exit = vi.spyOn(process, "exit");
  const error = vi.spyOn(console, "error");

  beforeEach(() => {
    exit.mockReset().mockImplementation((() => undefined) as never);
    error.mockReset().mockImplementation(() => undefined);
    vi.stubEnv("NEXT_RUNTIME", "nodejs");
    vi.stubEnv("NEXT_PHASE", "");
  });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  afterAll(() => {
    exit.mockRestore();
    error.mockRestore();
  });

  it("stops a production server that has no session secret", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("TEMPA_WEB_SESSION_SECRET", "");
    await register();
    expect(error).toHaveBeenCalledWith(expect.stringMatching(/TEMPA_WEB_SESSION_SECRET/));
    expect(exit).toHaveBeenCalledWith(1);
  });

  it("lets a production server with a valid secret start", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("TEMPA_WEB_SESSION_SECRET", SECRET);
    await register();
    expect(exit).not.toHaveBeenCalled();
  });
});
