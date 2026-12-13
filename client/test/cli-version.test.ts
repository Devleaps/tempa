import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  cliStatus,
  loginKey,
  parseUpdateHeader,
  parseVersion,
  rememberCliUpdate,
  rememberedCliUpdate,
  updateCommand,
  updateNotice,
} from "../src/cli-version.js";
import { cliVersionCheck } from "../src/doctor.js";
import type { Discovery } from "../src/discovery.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { repoContext, syncProfile } from "../src/sync.js";
import { VERSION } from "../src/version.js";
import type { FakeRequest } from "./helpers.js";
import { ENDPOINT, FakeControlPlane, discoveryDoc, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

describe("the version policy (TEMPA-114)", () => {
  it("parses versions as tempa-api does", () => {
    expect(parseVersion("0.2.1")).toEqual([0, 2, 1]);
    expect(parseVersion("v0.2.1")).toEqual([0, 2, 1]);
    expect(parseVersion("0.2.1-rc.1")).toEqual([0, 2, 1]);
    expect(parseVersion("0.2")).toBeUndefined();
    expect(parseVersion(null)).toBeUndefined();
  });

  it("puts a version below the minimum out of support, and never nags a development build", () => {
    expect(cliStatus("0.1.9", "0.2.0", "0.3.0")).toBe("unsupported");
    expect(cliStatus("0.2.0", "0.2.0", "0.3.0")).toBe("outdated");
    expect(cliStatus("0.10.0", "0.2.0", "0.9.0")).toBe("current"); // numeric, not text order
    expect(cliStatus("0.3.0", null, "0.3.0")).toBe("current");
    expect(cliStatus("0.0.0-dev", "0.2.0", "0.3.0")).toBe("unknown");
  });

  it("reads the X-Tempa-Cli-Update header", () => {
    expect(parseUpdateHeader("unsupported; minimum=0.2.0; latest=0.3.0")).toEqual({
      status: "unsupported",
      minimum: "0.2.0",
      latest: "0.3.0",
    });
    expect(parseUpdateHeader("outdated; latest=0.3.0")).toEqual({ status: "outdated", latest: "0.3.0" });
    expect(parseUpdateHeader("outdated; latest=<script>")).toEqual({ status: "outdated" });
    expect(parseUpdateHeader("shiny")).toBeUndefined();
    expect(parseUpdateHeader(null)).toBeUndefined();
  });

  it("remembers the answer per login, until the CLI itself changes", () => {
    const ctx = testContext();
    const acme = loginKey(ENDPOINT, "acme");
    const devleaps = loginKey(ENDPOINT, "devleaps");
    rememberCliUpdate(
      ctx,
      acme,
      new Headers({ "x-tempa-cli-update": "unsupported; minimum=0.2.0" }),
      "0.1.0",
    );
    expect(rememberedCliUpdate(ctx, acme, "0.1.0")).toEqual({ status: "unsupported", minimum: "0.2.0" });
    expect(rememberedCliUpdate(ctx, devleaps, "0.1.0")).toBeUndefined(); // another tenant's minimum
    expect(rememberedCliUpdate(ctx, acme, "0.2.0")).toBeUndefined(); // updated since
    rememberCliUpdate(ctx, acme, new Headers(), "0.1.0"); // a later answer without the header
    expect(rememberedCliUpdate(ctx, acme, "0.1.0")).toBeUndefined();
  });

  it("tells the developer how to update in their harness", () => {
    const text = updateNotice(
      { status: "unsupported", minimum: "0.2.0", latest: "0.3.0" },
      "claude-code",
      "0.1.0",
    );
    expect(text).toBe(
      "Tempa: this CLI (0.1.0) is no longer supported by your organisation (minimum 0.2.0, latest 0.3.0). It keeps working for now; update the plugin: claude plugin marketplace update devleaps && claude plugin update tempa@devleaps.",
    );
    expect(updateNotice({ status: "outdated", latest: "0.3.0" }, "copilot", "0.2.0")).toBe(
      "Tempa: CLI 0.3.0 is available (you have 0.2.0); update the plugin: copilot plugin marketplace update devleaps && copilot plugin update tempa@devleaps.",
    );
    expect(updateCommand("codex")).toContain("codex plugin marketplace upgrade devleaps");
  });
});

function setup(update?: string) {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const profiles: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = (req) => {
    profiles.push(req);
    return {
      json: makeProfile(ctx.clock.now),
      ...(update ? { headers: { "x-tempa-cli-update": update } } : {}),
    };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, cp, repo, profiles };
}

function sessionStart(cwd: string): HookPayload {
  const raw = readFileSync(new URL("./fixtures/claude-code/session-start.json", import.meta.url), "utf8");
  return { ...(JSON.parse(raw) as HookPayload), cwd };
}

describe("update notices in the session (TEMPA-114)", () => {
  it("sends its version with every request", async () => {
    const { ctx, repo, profiles } = setup();
    await syncProfile(ctx, repoContext(repo));
    expect(profiles[0]?.headers.get("x-tempa-cli-version")).toBe(VERSION);
  });

  it("shows the control plane's notice at SessionStart and keeps working", async () => {
    const { ctx, repo } = setup("unsupported; minimum=0.2.0; latest=0.3.0");
    const out = (await handleClaudeCodeHook(ctx, sessionStart(repo))) as {
      hookSpecificOutput: { additionalContext: string };
      systemMessage?: string;
    };
    expect(out.hookSpecificOutput.additionalContext).toContain("Tempa profile for");
    expect(out.systemMessage).toContain(
      `Tempa: this CLI (${VERSION}) is no longer supported by your organisation (minimum 0.2.0, latest 0.3.0).`,
    );
    expect(out.systemMessage).toContain("claude plugin update tempa@devleaps");
  });

  it("keeps the notice while the profile comes from the cache, and drops it once the server stops", async () => {
    const { ctx, cp, repo } = setup("outdated; latest=0.3.0");
    await handleClaudeCodeHook(ctx, sessionStart(repo));
    // Within the sync interval: no request, the remembered answer still applies.
    const cached = (await handleClaudeCodeHook(ctx, sessionStart(repo))) as { systemMessage?: string };
    expect(cached.systemMessage).toContain("CLI 0.3.0 is available");
    ctx.clock.now += 3600_000;
    cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
    const fresh = (await handleClaudeCodeHook(ctx, sessionStart(repo))) as { systemMessage?: string };
    expect(fresh.systemMessage).toBeUndefined();
  });
});

describe("the heartbeat (TEMPA-114)", () => {
  it("remembers the tenant's answer for the next session", async () => {
    const { ctx, cp, repo } = setup();
    cp.extra["POST /v1/heartbeat"] = () => ({
      json: { latest_cli_version: "0.3.0", update_available: true },
      headers: { "x-tempa-cli-update": "unsupported; minimum=0.3.0; latest=0.3.0" },
    });
    const raw = readFileSync(new URL("./fixtures/claude-code/stop.json", import.meta.url), "utf8");
    await handleClaudeCodeHook(ctx, { ...(JSON.parse(raw) as HookPayload), cwd: repo });
    expect(rememberedCliUpdate(ctx, loginKey(cp.endpoint, "devleaps"))).toEqual({
      status: "unsupported",
      minimum: "0.3.0",
      latest: "0.3.0",
    });
  });
});

describe("tempa doctor's CLI version check (TEMPA-114)", () => {
  const discovery = (cli: Discovery["cli"]): Discovery => ({ ...discoveryDoc(), signing_keys: [], cli });

  it("passes a supported CLI", () => {
    expect(
      cliVersionCheck(discovery({ latest_version: "0.3.0", min_version: "0.2.0" }), undefined, "0.3.0"),
    ).toEqual({
      name: "CLI version",
      status: "pass",
      detail: "0.3.0 (minimum 0.2.0, latest 0.3.0), supported",
    });
  });

  it("warns when an update is available", () => {
    const check = cliVersionCheck(discovery({ latest_version: "0.3.0" }), undefined, "0.2.0");
    expect(check).toMatchObject({ status: "warn", detail: "0.2.0 (latest 0.3.0): an update is available" });
    expect(check.fix).toContain("claude plugin update tempa@devleaps");
  });

  it("fails below the installation's or the tenant's minimum", () => {
    expect(
      cliVersionCheck(discovery({ latest_version: "0.3.0", min_version: "0.2.0" }), undefined, "0.1.0")
        .status,
    ).toBe("fail");
    // The tenant's minimum is higher than the installation's: the remembered answer says so.
    const tenant = cliVersionCheck(
      discovery({ latest_version: "0.3.0", min_version: "0.1.0" }),
      { status: "unsupported", minimum: "0.3.0", latest: "0.3.0" },
      "0.2.0",
    );
    expect(tenant).toMatchObject({
      status: "fail",
      detail: "0.2.0 (minimum 0.3.0, latest 0.3.0): no longer supported; it keeps working for now",
    });
  });

  it("does not judge a development build or an unreachable control plane", () => {
    expect(cliVersionCheck(undefined, undefined, "0.0.0-dev")).toMatchObject({ status: "pass" });
    expect(cliVersionCheck(undefined, undefined, "0.2.0")).toEqual({
      name: "CLI version",
      status: "pass",
      detail: "0.2.0",
    });
  });
});
