// Local policy evaluation in the hook (TEMPA-123b): the module is fetched by hash at session start, verified and
// cached, shell calls are decided from it without /v1/decide, and anything it cannot answer goes to the server.
import { existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { localEvaluationCheck } from "../src/doctor.js";
import type { Decision, PolicyWasm, Profile } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import type { BashEvent } from "../src/policy/evaluate.js";
import { LocalEvaluator, decideShell } from "../src/policy/evaluate.js";
import { bashParser } from "../src/policy/grammar.js";
import { modulePath, modulesDir, pruneModules, sha256Hex } from "../src/policy/modules.js";
import { ModuleError, loadModule } from "../src/policy/opa.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext, expectMode } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const FIXTURE = new Uint8Array(readFileSync(new URL("./fixtures/policy/fixture.wasm", import.meta.url)));
const NETWORK = new Uint8Array(readFileSync(new URL("./fixtures/policy/network.wasm", import.meta.url)));

const WASM: PolicyWasm = {
  sha256: sha256Hex(FIXTURE),
  size: FIXTURE.length,
  abi: "1.3",
  opa: "1.22.0",
  entrypoints: ["fixture/decisions", "fixture/guidances"],
};

const WHY = { node: "devleaps", mode: "locked" as const, version: "3f2c1a9" };

function payload(name: string, overrides: Partial<HookPayload>): HookPayload {
  const raw = JSON.parse(
    readFileSync(new URL(`./fixtures/claude-code/${name}.json`, import.meta.url), "utf8"),
  ) as HookPayload;
  return { ...raw, ...overrides };
}

interface Setup {
  ctx: TestContext;
  cp: FakeControlPlane;
  repo: string;
  decides: FakeRequest[];
  downloads: FakeRequest[];
}

const remoteAllow: Decision = {
  decision: "allow",
  reason: "the server allows it",
  guidance: null,
  policy_ids: ["remote"],
  bundle_version: "3f2c1a9",
};

function setup(
  options: { wasm?: PolicyWasm | null; served?: Uint8Array; settings?: Profile["settings"] } = {},
): Setup {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const decides: FakeRequest[] = [];
  const downloads: FakeRequest[] = [];
  const policies = {
    ...SIGNED_EXAMPLE.policies,
    bundles: [{ name: "fixture", why: WHY }],
    wasm: options.wasm === undefined ? WASM : options.wasm,
  };
  cp.extra["GET /v1/profile"] = () => ({
    json: makeProfile(ctx.clock.now, {
      policies,
      ...(options.settings ? { settings: options.settings } : {}),
    }),
  });
  cp.extra[`GET /v1/policy/wasm/${WASM.sha256}`] = (req) => {
    downloads.push(req);
    return { bytes: options.served ?? FIXTURE, headers: { "content-type": "application/wasm" } };
  };
  cp.extra["POST /v1/decide"] = (req) => {
    decides.push(req);
    return { json: remoteAllow };
  };
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, cp, repo, decides, downloads };
}

async function start(s: Setup): Promise<void> {
  await handleClaudeCodeHook(s.ctx, payload("session-start", { cwd: s.repo }));
}

function bash(s: Setup, command: string) {
  return handleClaudeCodeHook(
    s.ctx,
    payload("pre-tool-use-bash", { cwd: s.repo, tool_input: { command, description: "x" } }),
  ) as Promise<{ hookSpecificOutput: Record<string, unknown> } | undefined>;
}

function decisionEvents(ctx: TestContext) {
  return readSpool(ctx)
    .flatMap((f) => f.records)
    .filter((r) => r.event === "policy.decision")
    .map((r) => r.attributes);
}

describe("the policy module", () => {
  it("is fetched by hash at session start, verified, and cached with mode 0600", async () => {
    const s = setup();
    await start(s);
    expect(s.downloads).toHaveLength(1);
    expect(s.downloads[0]?.headers.get("authorization")).toBe("Bearer at-1");
    const path = modulePath(s.ctx, WASM.sha256);
    expect(readFileSync(path)).toEqual(Buffer.from(FIXTURE));
    expectMode(path, 0o600);

    await start(s); // a second session finds it cached
    expect(s.downloads).toHaveLength(1);
  });

  it("is not kept when the bytes do not match the signed profile, and /v1/decide decides", async () => {
    const tampered = new Uint8Array(FIXTURE);
    tampered[tampered.length - 1] = (FIXTURE.at(-1) ?? 0) ^ 0xff;
    const s = setup({ served: tampered });
    await start(s);
    expect(existsSync(modulePath(s.ctx, WASM.sha256))).toBe(false);
    const out = await bash(s, "rm -rf build");
    expect(out).toBeUndefined(); // the server allows it: Claude Code's own permissions decide (TEMPA-213)
    expect(s.decides).toHaveLength(1);
    expect(decisionEvents(s.ctx).at(-1)).toMatchObject({
      source: "remote",
      local_fallback: "not_downloaded",
    });
  });

  it("is never loaded when the file on disk was changed after the download", async () => {
    const s = setup();
    await start(s);
    writeFileSync(modulePath(s.ctx, WASM.sha256), Buffer.from("not the module"));
    await bash(s, "rm -rf build");
    expect(s.decides).toHaveLength(1);
  });

  it("is pruned once no cached profile names it", async () => {
    const s = setup();
    await start(s);
    const stale = "a".repeat(64);
    writeFileSync(join(modulesDir(s.ctx), `${stale}.wasm`), "old");
    writeFileSync(join(modulesDir(s.ctx), `${stale}.wasm.123.abc.tmp`), "in progress");
    expect(pruneModules(s.ctx)).toBe(1);
    expect(readdirSync(modulesDir(s.ctx)).sort()).toEqual([
      `${WASM.sha256}.wasm`,
      `${stale}.wasm.123.abc.tmp`,
    ]);
  });

  it("is checked by tempa doctor", async () => {
    const s = setup();
    const profile = makeProfile(s.ctx.clock.now, {
      policies: { ...SIGNED_EXAMPLE.policies, bundles: [{ name: "fixture", why: WHY }], wasm: WASM },
    });
    expect(await localEvaluationCheck(s.ctx, profile)).toMatchObject({ status: "warn", fix: "tempa sync" });
    await start(s);
    expect(await localEvaluationCheck(s.ctx, profile)).toEqual({
      name: "Local policies",
      status: "pass",
      detail: `policy module ${WASM.sha256.slice(0, 12)} (OPA 1.22.0): shell calls are decided here`,
    });
  });

  it("refuses a module that needs a host built-in Tempa does not run locally (the network)", async () => {
    await expect(loadModule(NETWORK, "1.3")).rejects.toThrow(ModuleError);
    await expect(loadModule(NETWORK, "1.3")).rejects.toThrow(/http\.send/);
    await expect(loadModule(FIXTURE, "2.0")).rejects.toThrow(/ABI 2\.0/);
  });
});

describe("a shell call", () => {
  it("is decided on the laptop, without /v1/decide, in the harness's format", async () => {
    const s = setup();
    await start(s);
    expect(await bash(s, "rm -rf build")).toEqual({
      hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "deny",
        // TEMPA-259: where to ask for an exception, on the endpoint's web app, and who decides
        permissionDecisionReason:
          "Tempa (fixture): rm is not allowed; use trash\n" +
          "Blocks legitimate work? Ask for an exception at https://tempa.example.test/me/decisions " +
          "(the Tempa admins of team-platform decide).",
      },
    });
    expect(await bash(s, "ls -la")).toBeUndefined(); // allowed: Claude Code's own permissions decide (TEMPA-213)
    expect((await bash(s, "git push origin main"))?.hookSpecificOutput.permissionDecision).toBe("ask");
    // A chain is only as allowed as its least-decided command: the profile's default (ask) decides make
    expect((await bash(s, "ls && make deploy"))?.hookSpecificOutput).toMatchObject({
      permissionDecision: "ask",
      permissionDecisionReason: expect.stringMatching(
        /^Tempa \(tempa\/default-decision\): No policy covers this command; the default for this profile is ask\.\nBlocks legitimate work\? /,
      ),
    });
    expect((await bash(s, "npm install"))?.hookSpecificOutput.additionalContext).toBe(
      "Prefer pnpm over npm.",
    );
    expect(s.decides).toEqual([]);
  });

  it("reports each local decision with its source and module", async () => {
    const s = setup();
    await start(s);
    await bash(s, "rm -rf build");
    expect(decisionEvents(s.ctx).at(-1)).toMatchObject({
      decision: "deny",
      policy_ids: ["fixture"],
      bundle_version: "3f2c1a9",
      tool_name: "Bash",
      source: "local",
      policy_module: WASM.sha256,
    });
  });

  it("that the server would check on PyPI goes to /v1/decide, and is denied locally when it cannot answer", async () => {
    const s = setup();
    await start(s);
    expect(await bash(s, "uv add requests")).toBeUndefined(); // allowed (TEMPA-213)
    expect(s.decides).toHaveLength(1);
    expect(decisionEvents(s.ctx).at(-1)).toMatchObject({ source: "remote", local_fallback: "needs_server" });

    // The server's answer when PyPI is down (#603): the package age is unknown, so the fixture's allow does not count
    s.cp.extra["POST /v1/decide"] = () => ({ status: 503, json: { detail: "down" } });
    expect((await bash(s, "uv add requests"))?.hookSpecificOutput).toMatchObject({
      permissionDecision: "deny",
      permissionDecisionReason: expect.stringContaining(
        "Tempa could not reach PyPI to check the age of package 'requests'. Try again later.",
      ),
    });
    expect(decisionEvents(s.ctx).at(-1)).toMatchObject({
      decision: "deny",
      policy_ids: ["fixture"],
      source: "local",
    });
  });

  it("that the server checks on PyPI waits longer for /v1/decide than other calls", async () => {
    const s = setup();
    await start(s);
    // The server answers after 1.3 s: past the plain budget (1 s), inside the PyPI one
    const online = s.ctx.fetch;
    s.ctx.fetch = async (input, init) => {
      if (String(input).includes("/v1/decide")) await new Promise((r) => setTimeout(r, 1300));
      return online(input, init);
    };
    expect(await bash(s, "uv add requests")).toBeUndefined(); // the server's allow, not the local deny
    expect(decisionEvents(s.ctx).at(-1)).toMatchObject({ source: "remote", local_fallback: "needs_server" });
  });

  it("decides fully offline from the module until the profile expires", async () => {
    const s = setup();
    await start(s);
    s.ctx.fetch = () => Promise.reject(new TypeError("fetch failed", { cause: { code: "ECONNREFUSED" } }));
    expect((await bash(s, "rm x"))?.hookSpecificOutput.permissionDecision).toBe("deny");
    expect(s.decides).toEqual([]);
  });

  it("goes to /v1/decide when the profile has no module, or local evaluation is switched off", async () => {
    const none = setup({ wasm: null });
    await start(none);
    await bash(none, "rm x");
    expect(none.decides).toHaveLength(1);
    expect(decisionEvents(none.ctx).at(-1)).toMatchObject({ source: "remote", local_fallback: "no_module" });

    const off = setup({ settings: { local_evaluation: { value: false, why: WHY } } });
    await start(off);
    await bash(off, "rm x");
    expect(off.decides).toHaveLength(1);
    expect(decisionEvents(off.ctx).at(-1)).toMatchObject({ local_fallback: "disabled" });

    const env = setup();
    env.ctx.env.TEMPA_LOCAL_EVALUATION = "0";
    await start(env);
    await bash(env, "rm x");
    expect(env.decides).toHaveLength(1);
  });

  it("leaves other tools to /v1/decide as before", async () => {
    const s = setup();
    await start(s);
    await handleClaudeCodeHook(
      s.ctx,
      payload("pre-tool-use-bash", { cwd: s.repo, tool_name: "Edit", tool_input: { file_path: "a.py" } }),
    );
    expect(s.decides).toHaveLength(1);
  });
});

describe("tempa policy", () => {
  it("parses a command, and decides it from the cached profile without running it", async () => {
    const s = setup();
    expect(await run(["policy", "parse", "cd src && ls -la"], s.ctx)).toBe(0);
    expect(JSON.parse(s.ctx.out.join("\n"))).toMatchObject({
      executable: "cd",
      chained: [{ executable: "ls" }],
    });
    s.ctx.out.length = 0;
    expect(await run(["policy", "parse", "case x in"], s.ctx)).toBe(1);
    expect(s.ctx.out[0]).toMatch(/^Does not parse/);

    expect(await run(["policy", "check", "--repo", s.repo, "rm x"], s.ctx)).toBe(1); // no profile yet
    await start(s);
    s.ctx.out.length = 0;
    expect(await run(["policy", "check", "--repo", s.repo, "--", "rm", "-rf", "x"], s.ctx)).toBe(0);
    expect(JSON.parse(s.ctx.out.join("\n"))).toMatchObject({
      decision: "deny",
      policy_ids: ["fixture"],
      policy_module: WASM.sha256,
    });
    expect(s.decides).toEqual([]);
  });
});

describe("decideShell", () => {
  const event = (command: string, bundles = ["fixture"]): BashEvent => ({
    session_id: "s",
    source_client: "claude-code",
    tool_name: "Bash",
    command,
    parameters: {},
    enabled_bundles: bundles,
    workspace_root: "/workspace",
    cwd: "/workspace",
    home: null,
  });

  it("names the bundles that give the outcome on their own, or the default", async () => {
    const evaluator = new LocalEvaluator(await loadModule(FIXTURE, "1.3"), await bashParser());
    expect(decideShell(evaluator, event("rm x", ["fixture", "other"]), "ask", "v9").decision).toEqual({
      decision: "deny",
      reason: "rm is not allowed; use trash",
      guidance: null,
      policy_ids: ["fixture"],
      bundle_version: "v9",
    });
    expect(decideShell(evaluator, event("make"), "deny", "v9").decision).toMatchObject({
      decision: "deny",
      reason: "No policy covers this command; the default for this profile is deny.",
      policy_ids: ["tempa/default-decision"],
    });
    // A command that does not parse gets no policy decision, as on the server: the default
    expect(decideShell(evaluator, event("case x in"), "ask", "v9").decision.policy_ids).toEqual([
      "tempa/default-decision",
    ]);
    // Outside the workspace nothing is allowed; the default decides
    expect(decideShell(evaluator, event("cd /etc && ls"), "ask", "v9").decision.decision).toBe("ask");
    expect(decideShell(evaluator, event("uv add httpx"), "ask", "v9").needsServer).toBe(true);
    expect(decideShell(evaluator, event("uv sync"), "ask", "v9").needsServer).toBe(false);
    // Without the server's PyPI lookup the local answer is the server's when PyPI is down: a deny that says so
    expect(
      decideShell(evaluator, event(`uv add --dev "httpx[http2]>=0.27"`), "allow", "v9").decision,
    ).toMatchObject({
      decision: "deny",
      reason: "Tempa could not reach PyPI to check the age of package 'httpx'. Try again later.",
    });
    expect(decideShell(evaluator, event("ls && pip install httpx"), "allow", "v9").decision).toMatchObject({
      decision: "deny",
      reason: "Tempa could not reach PyPI to check the age of package 'httpx'. Try again later.",
    });
  });
});
