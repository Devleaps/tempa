// The Copilot cloud agent opt-in (TEMPA-163): `tempa copilot cloud-agent enable` builds a branch with the hook
// and the offline bundle without touching the working tree, pushes it and opens a PR (never merges); the
// committed hook decides from the bundle alone, offline.
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import type { CloudAgentBundle } from "../src/cloud-agent/bundle.js";
import { BUNDLE_DIR, BUNDLE_KIND, hooksFile, parseBundle } from "../src/cloud-agent/bundle.js";
import { copilotCommand } from "../src/commands/copilot.js";
import { hook } from "../src/commands/hook.js";
import type { PolicyWasm, Profile } from "../src/generated/index.js";
import { sha256Hex } from "../src/policy/modules.js";
import type { KeyPair } from "./profiles.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import {
  SIGNED_EXAMPLE,
  TEST_PAIR,
  TEST_SIGNING_KEY,
  gitRepo,
  makeProfile,
  newKeyPair,
  signDocument,
} from "./profiles.js";

/** What GET /v1/cloud-agent/bundle answers (api/tempa_api/profile/cloud_agent.py): the policies, signed. */
function serverBundle(profile: Profile, pair: KeyPair = TEST_PAIR): CloudAgentBundle {
  const wasm = profile.policies.wasm as PolicyWasm;
  const unsigned = {
    kind: BUNDLE_KIND,
    format: 1 as const,
    generated_at: new Date(0).toISOString(),
    cli_version: "0.1.4",
    tenant: { id: profile.tenant.id, name: profile.tenant.name },
    node: profile.node.path,
    repo: profile.repo ?? null,
    profile_version: profile.version,
    policies: {
      bundles: profile.policies.bundles.map((b) => b.name),
      default_decision: profile.policies.default_decision,
      allow_external_mcp: profile.policies.allow_external_mcp ?? true,
      wasm,
    },
    offline: profile.offline,
  };
  return signDocument({ ...unsigned, signature: undefined }, pair) as unknown as CloudAgentBundle;
}

const PINNED = `${TEST_SIGNING_KEY.key_id}:${TEST_SIGNING_KEY.public_key}`;

const FIXTURE = new Uint8Array(readFileSync(new URL("./fixtures/policy/fixture.wasm", import.meta.url)));
const WASM: PolicyWasm = {
  sha256: sha256Hex(FIXTURE),
  size: FIXTURE.length,
  abi: "1.3",
  opa: "1.22.0",
  entrypoints: ["fixture/decisions", "fixture/guidances"],
};
const WHY = { node: "devleaps", mode: "locked" as const, version: "3f2c1a9" };
const REMOTE = "git@github.com:Devleaps/shop.git";

function profileWith(now: number, policies: Partial<Profile["policies"]> = {}): Profile {
  return makeProfile(now, {
    policies: {
      ...SIGNED_EXAMPLE.policies,
      bundles: [{ name: "fixture", why: WHY }],
      wasm: WASM,
      ...policies,
    },
  });
}

const git = (dir: string, ...args: string[]) =>
  execFileSync("git", ["-C", dir, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();

interface Setup {
  ctx: TestContext;
  repo: string;
  origin: string;
  cli: string;
  opened: string[][];
  run: (...args: string[]) => Promise<number>;
}

function setup(profile?: (now: number) => Profile): Setup {
  const ctx = testContext();
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: (profile ?? profileWith)(ctx.clock.now) });
  cp.extra["GET /v1/cloud-agent/bundle"] = () => {
    const p = (profile ?? profileWith)(ctx.clock.now);
    if (!p.policies.wasm)
      return { status: 409, json: { detail: "This repo's profile has no compiled policy module" } };
    return { json: serverBundle(p) };
  };
  cp.extra[`GET /v1/policy/wasm/${WASM.sha256}`] = () => ({ bytes: FIXTURE });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);

  const origin = tempDir();
  execFileSync("git", ["init", "-q", "--bare", "-b", "main", origin]);
  const repo = gitRepo(tempDir(), { origin: REMOTE });
  // Pushes to github.com go to the local bare repo; Tempa still sees the GitHub remote
  git(repo, "config", `url.${origin}.insteadOf`, REMOTE);
  writeFileSync(join(repo, "README.md"), "# bridge\n");
  git(repo, "add", "README.md");
  git(repo, "commit", "-q", "-m", "initial");
  git(repo, "push", "-q", "origin", "main");
  git(repo, "fetch", "-q", "origin");
  git(repo, "remote", "set-head", "origin", "main");

  const cli = join(tempDir(), "tempa.js");
  writeFileSync(cli, '#!/usr/bin/env node\nvar EMBEDDED_WASM = { bash: "H4sI", runtime: "H4sI" };\n');
  const opened: string[][] = [];
  const command = copilotCommand((slug, args) => {
    opened.push([slug, ...args]);
    return "https://github.com/Devleaps/shop/pull/7";
  });
  const run = (...args: string[]) => {
    const options: Record<string, string | true> = { repo, cli };
    const positionals: string[] = [];
    for (let i = 0; i < args.length; i++) {
      const a = args[i] as string;
      if (a === "--no-push") options["no-push"] = true;
      else if (a.startsWith("--")) options[a.slice(2)] = args[++i] as string;
      else positionals.push(a);
    }
    return command(ctx, { positionals, options });
  };
  return { ctx, repo, origin, cli, opened, run };
}

describe("tempa copilot cloud-agent enable", () => {
  it("pushes a branch with the hook and the offline bundle and opens a PR, leaving the checkout alone", async () => {
    const s = setup();
    writeFileSync(join(s.repo, "wip.txt"), "uncommitted\n");
    git(s.repo, "add", "wip.txt");
    const status = git(s.repo, "status", "--porcelain");

    expect(await s.run("cloud-agent", "enable")).toBe(0);
    const branch = "tempa/copilot-cloud-agent-3f2c1a9";
    expect(s.ctx.out.join("\n")).toContain("Pull request: https://github.com/Devleaps/shop/pull/7");
    // The working tree, the index and HEAD are as they were
    expect(git(s.repo, "status", "--porcelain")).toBe(status);
    expect(git(s.repo, "rev-parse", "--abbrev-ref", "HEAD")).toBe("main");
    expect(existsSync(join(s.repo, ".github"))).toBe(false);

    const show = (path: string) => git(s.origin, "show", `${branch}:${path}`);
    expect(git(s.origin, "log", "--format=%s", "-1", branch)).toBe(
      "chore: add Tempa guardrails for the Copilot cloud agent",
    );
    expect(git(s.origin, "rev-parse", `${branch}^`)).toBe(git(s.origin, "rev-parse", "main"));
    expect(show("README.md")).toBe("# bridge");
    expect(`${show(".github/hooks/tempa.json")}\n`).toBe(hooksFile(TEST_SIGNING_KEY));
    expect(show(".github/hooks/tempa.json")).toContain(`--bundle-key ${PINNED}`);
    const bundle = parseBundle(show(".github/tempa/bundle.json"));
    expect(bundle.signature.key_id).toBe(TEST_SIGNING_KEY.key_id); // committed as the control plane signed it
    expect(bundle).toMatchObject({
      tenant: { id: SIGNED_EXAMPLE.tenant.id },
      profile_version: "3f2c1a9",
      policies: { bundles: ["fixture"], default_decision: "ask", wasm: WASM },
    });
    expect(JSON.stringify(bundle)).not.toContain(SIGNED_EXAMPLE.user ?? "no user");
    expect(JSON.stringify(bundle)).not.toContain("mcp.orq.ai");
    const wasm = execFileSync("git", ["-C", s.origin, "show", `${branch}:.github/tempa/policy.wasm`]);
    expect(sha256Hex(new Uint8Array(wasm))).toBe(WASM.sha256);
    expect(show(".github/tempa/tempa.mjs")).toBe(readFileSync(s.cli, "utf8").trim());
    expect(show(".github/tempa/README.md")).toContain("does not have to allow any Tempa host");

    const [slug, ...args] = s.opened[0] ?? [];
    expect(slug).toBe("devleaps/shop"); // normalised; GitHub ignores the case
    expect(args.slice(0, 4)).toEqual(["--base", "main", "--head", branch]);
    expect(args.at(-1)).toContain("no host has to be allowlisted");
    expect(args.at(-1)).toContain("Nothing changes until a person with write access merges it");
  });

  it("never moves an existing branch, and with --no-push only builds it", async () => {
    const s = setup();
    expect(await s.run("cloud-agent", "enable", "--no-push", "--branch", "tempa/try")).toBe(0);
    expect(s.opened).toEqual([]);
    expect(git(s.repo, "log", "--format=%s", "-1", "tempa/try")).toContain("Copilot cloud agent");
    expect(git(s.origin, "branch", "--list", "tempa/try")).toBe("");
    expect(s.ctx.out.join("\n")).toContain("Not pushed (--no-push)");

    expect(await s.run("cloud-agent", "enable", "--no-push", "--branch", "tempa/try")).toBe(1);
    expect(s.ctx.err.join("\n")).toMatch(/git update-ref failed/);
  });

  it("refuses what it cannot ship: another host, a CLI without the grammar, a profile without a module", async () => {
    const other = setup();
    git(other.repo, "remote", "set-url", "origin", "git@gitlab.com:Devleaps/shop.git");
    expect(await other.run("cloud-agent", "enable", "--no-push")).toBe(1);
    expect(other.ctx.err.join("\n")).toContain("runs on GitHub repos");

    const source = setup();
    writeFileSync(source.cli, "console.log('not bundled')\n");
    expect(await source.run("cloud-agent", "enable", "--no-push")).toBe(1);
    expect(source.ctx.err.join("\n")).toContain("not the bundled tempa CLI");

    const none = setup((now) => profileWith(now, { wasm: null }));
    expect(await none.run("cloud-agent", "enable", "--no-push")).toBe(1);
    expect(none.ctx.err.join("\n")).toContain("no compiled policy module");
  });
});

const DIST = fileURLToPath(new URL("../dist/tempa.js", import.meta.url));

describe.skipIf(!existsSync(DIST))("the committed hook, end to end with the built CLI", () => {
  it("runs from .github/hooks/tempa.json's command, from any directory of the repo", () => {
    const repo = gitRepo(tempDir(), { origin: REMOTE });
    const dir = join(repo, BUNDLE_DIR);
    mkdirSync(join(repo, "src"), { recursive: true });
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "tempa.mjs"), readFileSync(DIST));
    writeFileSync(join(dir, "policy.wasm"), FIXTURE);
    writeFileSync(join(dir, "bundle.json"), JSON.stringify(serverBundle(profileWith(Date.now()))));
    const hooks = JSON.parse(hooksFile(TEST_SIGNING_KEY)) as { hooks: { preToolUse: { bash: string }[] } };
    const command = hooks.hooks.preToolUse[0]?.bash as string;
    const payload = {
      sessionId: "s",
      timestamp: Date.now(),
      cwd: repo,
      toolName: "bash",
      toolArgs: '{"command":"rm -rf x"}',
    };
    const out = spawnSync("bash", ["-c", command], {
      cwd: join(repo, "src"),
      input: JSON.stringify(payload),
      encoding: "utf8",
      env: { PATH: process.env.PATH, HOME: tempDir() },
    });
    expect(out.status, out.stderr).toBe(0);
    expect(JSON.parse(out.stdout)).toEqual({
      permissionDecision: "deny",
      permissionDecisionReason: "Tempa (fixture): rm is not allowed; use trash",
    });
  });
});

describe("the cloud agent's hook", () => {
  function bundleDir(
    policies: Partial<Profile["policies"]> = {},
    module: Uint8Array = FIXTURE,
    pair: KeyPair = TEST_PAIR,
  ): string {
    const dir = join(tempDir(), BUNDLE_DIR);
    mkdirSync(dir, { recursive: true });
    writeFileSync(
      join(dir, "bundle.json"),
      JSON.stringify(serverBundle(profileWith(Date.now(), policies), pair)),
    );
    writeFileSync(join(dir, "policy.wasm"), module);
    return dir;
  }

  interface Ask {
    ctx?: TestContext;
    session?: string;
    key?: string | null;
  }

  async function answer(dir: string, toolName: string, toolArgs: unknown, ask: Ask = {}) {
    const ctx = ask.ctx ?? testContext();
    ctx.out.length = 0;
    ctx.err.length = 0;
    ctx.fetch = () => {
      throw new Error("the cloud agent's hook must not use the network");
    };
    const payload = {
      sessionId: ask.session ?? "s-1",
      timestamp: Date.now(),
      cwd: join(dir, "..", ".."),
      toolName,
      toolArgs: JSON.stringify(toolArgs),
    };
    ctx.readStdin = async () => JSON.stringify(payload);
    const key = ask.key === undefined ? PINNED : ask.key;
    const code = await hook(ctx, {
      positionals: [],
      options: {
        harness: "copilot",
        event: "preToolUse",
        bundle: dir,
        ...(key ? { "bundle-key": key } : {}),
      },
    });
    // Nothing written outside the repo but the session's own copy of the bundle (TEMPA-226).
    if (existsSync(ctx.tempaHome)) expect(readdirSync(ctx.tempaHome)).toEqual(["cloud-agent"]);
    return { code, out: ctx.out[0] ? (JSON.parse(ctx.out[0]) as Record<string, string>) : undefined, ctx };
  }

  describe("guards its own files (TEMPA-226)", () => {
    it("denies edits and writes to the bundle folder and the hooks, and shell commands that name them", async () => {
      const dir = bundleDir();
      const root = join(dir, "..", "..");
      for (const [tool, args] of [
        ["edit", { path: join(root, ".github/tempa/bundle.json") }],
        ["create", { path: ".github/tempa/tempa.mjs" }],
        ["edit", { path: join(root, ".github/hooks/tempa.json") }],
        ["create", { path: ".github/hooks/other.json" }],
        ["bash", { command: "sed -i s/ask/allow/ .github/tempa/bundle.json" }],
        ["bash", { command: "rm .github/hooks/tempa.json" }],
      ] as const) {
        const out = (await answer(dir, tool, args)).out;
        expect(out?.permissionDecision, `${tool} ${JSON.stringify(args)}`).toBe("deny");
        expect(out?.permissionDecisionReason).toContain("Tempa's guardrails");
      }
      expect((await answer(dir, "edit", { path: join(root, "src/app.ts") })).out).toBeUndefined();
    });

    it("blocks everything when the bundle was edited after signing", async () => {
      const dir = bundleDir();
      const bundle = JSON.parse(readFileSync(join(dir, "bundle.json"), "utf8")) as CloudAgentBundle;
      bundle.offline.default_decision = "allow";
      writeFileSync(join(dir, "bundle.json"), JSON.stringify(bundle));
      const result = await answer(dir, "bash", { command: "ls" });
      expect(result.code).toBe(2);
      expect(result.ctx.err[0]).toMatch(/signature does not verify.*fail closed/);
    });

    it("refuses a bundle signed with another key, and a hooks file without a pinned key", async () => {
      const other = await answer(bundleDir({}, FIXTURE, newKeyPair("tempa-2")), "bash", { command: "ls" });
      expect(other.code).toBe(2);
      expect(other.ctx.err[0]).toContain(`not the pinned key ${TEST_SIGNING_KEY.key_id}`);
      const unpinned = await answer(bundleDir(), "bash", { command: "ls" }, { key: null });
      expect(unpinned.code).toBe(2);
      expect(unpinned.ctx.err[0]).toContain("predate signed bundles");
    });

    it("reads the bundle once per session: a bundle switched mid-session is not used", async () => {
      const dir = bundleDir();
      const ctx = testContext();
      expect((await answer(dir, "bash", { command: "make deploy" }, { ctx })).out?.permissionDecision).toBe(
        "ask",
      );
      // Another validly signed bundle (laxer) appears in the repo mid-session.
      const lax = bundleDir({ default_decision: "allow" });
      writeFileSync(join(dir, "bundle.json"), readFileSync(join(lax, "bundle.json")));
      expect((await answer(dir, "bash", { command: "make deploy" }, { ctx })).out?.permissionDecision).toBe(
        "ask",
      );
      // A new session reads the repo's bundle again.
      const fresh = await answer(dir, "bash", { command: "make deploy" }, { ctx, session: "s-2" });
      expect(fresh.out?.permissionDecision).toBe("allow");
    });
  });

  it("decides shell calls from the committed module, offline", async () => {
    const dir = bundleDir();
    expect((await answer(dir, "bash", { command: "rm -rf build" })).out).toEqual({
      permissionDecision: "deny",
      permissionDecisionReason: "Tempa (fixture): rm is not allowed; use trash",
    });
    expect((await answer(dir, "bash", { command: "ls -la" })).out?.permissionDecision).toBe("allow");
    expect((await answer(dir, "bash", { command: "make deploy" })).out?.permissionDecision).toBe("ask");
    expect((await answer(dir, "view", { path: "x" })).out?.permissionDecision).toBe("allow");
    expect((await answer(dir, "edit", { path: "x" })).out).toBeUndefined(); // left to Copilot
  });

  it("follows allow_external_mcp for MCP tools, since Tempa's proxy does not run there", async () => {
    expect((await answer(bundleDir(), "github-list_issues", {})).out).toBeUndefined();
    const closed = bundleDir({ allow_external_mcp: false });
    expect((await answer(closed, "github-list_issues", {})).out?.permissionDecision).toBe("deny");
  });

  it("falls back to the offline default when the module was changed, and fails closed without a bundle", async () => {
    const tampered = new Uint8Array(FIXTURE);
    tampered[8] = (FIXTURE[8] ?? 0) ^ 0xff;
    const out = (await answer(bundleDir({}, tampered), "bash", { command: "ls" })).out;
    expect(out?.permissionDecision).toBe(SIGNED_EXAMPLE.offline.default_decision);
    expect(out?.permissionDecisionReason).toContain("policy.wasm missing or changed");

    const missing = await answer(join(tempDir(), "nothing"), "bash", { command: "ls" });
    expect(missing.code).toBe(2);
    expect(missing.ctx.err[0]).toContain("fail closed");
  });
});
