// A device that logged in with this CLI pins the signing keys at `tempa login` (TEMPA-237), so its syncs verify with
// the pins and never fetch the discovery document. What reads the cached discovery document (doctor's profile check,
// the Claude Code telemetry env block) must still work there: the bug a Windows customer hit, where `tempa sync`
// passed and `tempa doctor` said "signed with unknown key", with telemetry silently off.
import { readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { cachedDiscovery, discoveryCachePath } from "../src/discovery.js";
import type { ExecFn } from "../src/doctor.js";
import { defaultExec, runChecks } from "../src/doctor.js";
import { ENDPOINT, FakeControlPlane, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const exec: ExecFn = async (command, args, opts) =>
  command === "claude" ? { code: null, stdout: "", stderr: "ENOENT" } : defaultExec(command, args, opts);

async function freshDevice() {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/telemetry/token"] = () => ({ json: telemetryTokenBody(ctx.clock.now) });
  ctx.fetch = cp.fetch;
  expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  ctx.cwd = repo;
  return { ctx, cp, repo };
}

const settings = (home: string) =>
  JSON.parse(readFileSync(join(home, ".claude", "settings.json"), "utf8")) as Record<string, unknown>;

describe("a device that logged in with this CLI", () => {
  it("caches the discovery document at login", async () => {
    const { ctx } = await freshDevice();
    expect(cachedDiscovery(ctx, ENDPOINT)?.document.signing_keys.map((k) => k.key_id)).toEqual([
      TEST_SIGNING_KEY.key_id,
    ]);
  });

  it("passes doctor's profile check after a sync", async () => {
    const { ctx, repo } = await freshDevice();
    expect(await run(["sync"], ctx)).toBe(0);
    const results = await runChecks(ctx, { exec, repoDir: repo });
    const profile = results.find((r) => r.name === "Profile");
    expect(profile?.status, profile?.detail).toBe("pass");
  });

  it("writes the telemetry env block at its first sync", async () => {
    const { ctx } = await freshDevice();
    expect(await run(["sync"], ctx)).toBe(0);
    const written = settings(ctx.home);
    expect(written.otelHeadersHelper).toBeTruthy();
    expect((written.env as Record<string, string>).OTEL_EXPORTER_OTLP_ENDPOINT).toBe(
      cachedDiscovery(ctx, ENDPOINT)?.document.otel_endpoint,
    );
  });

  it("heals a device that has pins but no cached discovery document at its next sync", async () => {
    const { ctx, repo } = await freshDevice();
    // As a device that logged in with an earlier CLI of this line has it: pinned keys, no discovery cache.
    rmSync(discoveryCachePath(ctx, ENDPOINT), { force: true });
    expect(await run(["sync"], ctx)).toBe(0);
    expect(cachedDiscovery(ctx, ENDPOINT)).toBeDefined();
    expect(settings(ctx.home).otelHeadersHelper).toBeTruthy();
    const results = await runChecks(ctx, { exec, repoDir: repo });
    expect(results.find((r) => r.name === "Profile")?.status).toBe("pass");
  });

  it("doctor verifies with the pinned keys, even without a cached discovery document", async () => {
    const { ctx, repo } = await freshDevice();
    expect(await run(["sync"], ctx)).toBe(0);
    rmSync(discoveryCachePath(ctx, ENDPOINT), { force: true });
    const results = await runChecks(ctx, { exec, repoDir: repo });
    const profile = results.find((r) => r.name === "Profile");
    expect(profile?.detail).not.toContain("unknown key");
    expect(profile?.status).toBe("pass");
  });
});
