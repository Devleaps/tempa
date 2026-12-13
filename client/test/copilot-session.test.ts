// Copilot telemetry per repo (TEMPA-199): Copilot runs its headers provider from the home directory with a small
// environment, so the `copilot` wrapper records the repo under the process id Copilot gets, and the provider finds
// it by its parent process.
import { execFileSync, spawnSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readdirSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { otelScript } from "../src/render/copilot.js";
import {
  ancestors,
  copilotSessionDir,
  copilotSessionsDir,
  recordCopilotSession,
} from "../src/telemetry/copilot-session.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const COPILOT_PID = 4242;

function setup(): { ctx: TestContext; tokens: FakeRequest[]; repo: string } {
  const ctx = testContext();
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const tokens: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/telemetry/token"] = (req) => {
    tokens.push(req);
    return { json: telemetryTokenBody(ctx.clock.now, tokens.length) };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  ctx.cwd = repo;
  return { ctx, tokens, repo };
}

/** What Copilot CLI 1.0.105 gives `telemetry.headersProvider` (TEMPA-167): no TEMPA_*, started in the home. */
function asCopilotProvider(ctx: TestContext, parentPid: number): void {
  ctx.env = {
    HOME: ctx.home,
    LANG: "en_US.UTF-8",
    PATH: "/usr/bin:/bin",
    PWD: ctx.home,
    SHLVL: "1",
    TMPDIR: "/tmp",
  };
  ctx.cwd = ctx.home;
  ctx.parentPid = parentPid;
}

const repoAsked = (request: FakeRequest | undefined) =>
  (JSON.parse(request?.body ?? "{}") as { repo: unknown }).repo;

describe("the headers provider finds its Copilot session's repo", () => {
  it("from what the wrapper recorded, with only Copilot's environment allowlist", async () => {
    const { ctx, tokens, repo } = setup();
    expect(await run(["otel-env", "--harness", "copilot", "--pid", String(COPILOT_PID)], ctx)).toBe(0);
    expect(readdirSync(copilotSessionsDir(ctx))).toEqual([`${COPILOT_PID}.json`]);
    asCopilotProvider(ctx, COPILOT_PID);
    ctx.out.length = 0;
    expect(await run(["otel-headers", "--harness", "copilot"], ctx)).toBe(0);
    // The repo's token, cached from the wrapper's start: no token for the home directory.
    expect(JSON.parse(ctx.out[0] ?? "{}")).toEqual({ Authorization: "Bearer ttk-1" });
    expect(tokens.map(repoAsked)).toEqual(["git@github.com:Devleaps/shop.git"]);
    // The git root, as git reports it (macOS resolves /var to /private/var).
    expect(realpathSync(copilotSessionDir(ctx) ?? "")).toBe(realpathSync(repo));
  });

  it("falls back to the home directory (the login's default node) for a Copilot the wrapper did not start", async () => {
    const { ctx, tokens } = setup();
    await run(["otel-env", "--harness", "copilot", "--pid", String(COPILOT_PID)], ctx);
    asCopilotProvider(ctx, COPILOT_PID + 1);
    expect(await run(["otel-headers", "--harness", "copilot"], ctx)).toBe(0);
    expect(tokens.map(repoAsked)).toEqual(["git@github.com:Devleaps/shop.git", null]);
  });

  it("still takes TEMPA_REPO_DIR when the environment has it", async () => {
    const { ctx, tokens, repo } = setup();
    asCopilotProvider(ctx, COPILOT_PID);
    ctx.env.TEMPA_REPO_DIR = repo;
    expect(await run(["otel-headers", "--harness", "copilot"], ctx)).toBe(0);
    expect(tokens.map(repoAsked)).toEqual(["git@github.com:Devleaps/shop.git"]);
  });

  it("records only for the wrapper, which passes --pid, and only a process id", async () => {
    const { ctx } = setup();
    expect(await run(["otel-env", "--harness", "copilot"], ctx)).toBe(0);
    expect(existsSync(copilotSessionsDir(ctx))).toBe(false);
    expect(await run(["otel-env", "--harness", "copilot", "--pid", "12; rm"], ctx)).toBe(2);
    expect(await run(["otel-env", "--harness", "codex", "--pid", "12"], ctx)).toBe(0);
    expect(existsSync(copilotSessionsDir(ctx))).toBe(false);
  });

  it("ignores a record whose repo is gone", () => {
    const { ctx } = setup();
    recordCopilotSession(ctx, COPILOT_PID, join(tempDir(), "removed"));
    ctx.parentPid = COPILOT_PID;
    expect(copilotSessionDir(ctx)).toBeUndefined();
  });
});

describe.skipIf(process.platform === "win32")("Copilot's process", () => {
  it("is found among the provider's ancestors when Copilot starts it through a helper", () => {
    expect(ancestors(process.pid, process.platform)[0]).toBe(process.ppid);
    const { ctx, repo } = setup();
    recordCopilotSession(ctx, process.ppid, repo);
    ctx.parentPid = process.pid;
    expect(copilotSessionDir(ctx)).toBe(repo);
  });

  it("drops the records of processes that have ended", () => {
    const { ctx, repo } = setup();
    const ended = spawnSync("true").pid;
    recordCopilotSession(ctx, ended, repo);
    recordCopilotSession(ctx, process.pid, repo);
    expect(readdirSync(copilotSessionsDir(ctx))).toEqual([`${process.pid}.json`]);
  });

  // The wrapper's subshell becomes Copilot (`exec copilot`), so the id it passes is Copilot's own, in every shell
  // a developer may load it from.
  const shells = ["/bin/sh", "/bin/bash", "/bin/zsh"].filter((s) => existsSync(s));
  it.each(shells)("passes Copilot's own process id from %s", (shell) => {
    const dir = tempDir();
    const bin = join(dir, "bin");
    mkdirSync(bin);
    writeFileSync(join(bin, "copilot"), '#!/bin/sh\necho "recorded=$TEMPA_TEST_PID copilot=$$"\n');
    // A fake tempa: `otel-env --harness copilot --pid <pid>` prints the pid as an export.
    writeFileSync(join(bin, "fake-tempa"), '#!/bin/sh\necho "export TEMPA_TEST_PID=$5"\n');
    for (const f of ["copilot", "fake-tempa"]) chmodSync(join(bin, f), 0o755);
    const script = join(dir, "copilot-otel.sh");
    writeFileSync(script, otelScript(join(bin, "fake-tempa")).content);
    const out = execFileSync(shell, ["-c", `. '${script}'; copilot`], {
      encoding: "utf8",
      env: { PATH: `${bin}:/usr/bin:/bin` },
    });
    const match = /^recorded=(\d+) copilot=(\d+)$/.exec(out.trim());
    expect(match?.[1]).toBeDefined();
    expect(match?.[1]).toBe(match?.[2]);
  });
});
