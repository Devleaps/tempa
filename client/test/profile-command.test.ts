// `tempa profile` (TEMPA-258): what the developer's agent gets in a repo, and why, from the signed profile.
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { Profile } from "../src/generated/index.js";
import type { FakeRequest } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo } from "./profiles.js";

const REMOTE = "https://github.com/Devleaps/shop";

function setup(overrides: Partial<Profile> = {}, matchedBy = "repo") {
  const ctx = testContext();
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = (req) => ({
    json: cp.profileFor(req, overrides),
    headers: { "X-Tempa-Node": "team-platform", "X-Tempa-Matched-By": matchedBy },
  });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  return { ctx, cp };
}

function profileCalls(cp: FakeControlPlane): FakeRequest[] {
  return cp.calls.filter((c) => c.url.pathname === "/v1/profile");
}

describe("tempa profile", () => {
  it("prints what the agent gets in the repo, and why", async () => {
    const { ctx } = setup();
    const dir = gitRepo(tempDir(), { origin: REMOTE });
    expect(await run(["profile", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out).toEqual([
      "Tempa profile for github.com/devleaps/shop",
      "  Team       team-platform (devleaps.opco-nl.team-platform)",
      "             This repo belongs to team-platform, so your agent gets that team's profile.",
      "  Tenant     devleaps",
      "  Version    3f2c1a9, fetched just now, valid for 7 more days",
      "",
      "Standards (1)",
      "  python-fastapi  set by team-platform (extendable)",
      "Skills (1)",
      "  tdd-workflow  set by devleaps (extendable)",
      "Guardrails",
      "  Policies   universal (set by devleaps, locked)",
      "  No match   ask",
      "  Ask        Bash(git push:*)",
      "  Deny       Bash(terraform apply:*)",
      "MCP endpoints (1)",
      "  company-docs  https://mcp.orq.ai/v1/devleaps/company-docs, your Tempa login, all tools; set by devleaps (extendable)",
      "Telemetry    on (prompt text off, tool details off)",
      "Fail mode    ask: when Tempa cannot decide, your agent asks first (Read, Glob, Grep stay allowed)",
    ]);
    expect(ctx.err).toEqual([]);
  });

  it("prints the same in the repo, with --repo PATH and with --repo URL", async () => {
    const { ctx, cp } = setup();
    const dir = gitRepo(tempDir(), { origin: REMOTE });
    const outputs: string[][] = [];
    for (const [cwd, args] of [
      [dir, ["profile"]],
      [tempDir(), ["profile", "--repo", dir]],
      [tempDir(), ["profile", "--repo", REMOTE]],
      [tempDir(), ["profile", "--repo", "git@github.com:Devleaps/shop.git"]],
    ] as const) {
      ctx.out.length = 0;
      ctx.cwd = cwd;
      expect(await run([...args], ctx)).toBe(0);
      outputs.push([...ctx.out]);
    }
    expect(outputs[0]?.[0]).toBe("Tempa profile for github.com/devleaps/shop");
    for (const out of outputs.slice(1)) expect(out).toEqual(outputs[0]);
    expect(profileCalls(cp).map((c) => c.url.searchParams.get("repo"))).toEqual([
      REMOTE,
      REMOTE,
      REMOTE,
      "git@github.com:Devleaps/shop.git",
    ]);
  });

  it("refuses a --repo that is neither a folder nor a git remote", async () => {
    const { ctx } = setup();
    expect(await run(["profile", "--repo", "not a repo"], ctx)).toBe(2);
    expect(ctx.err[0]).toContain("--repo: not a folder or a git remote: not a repo");
  });

  it("prints JSON for scripts with --json", async () => {
    const { ctx } = setup();
    const dir = gitRepo(tempDir(), { origin: REMOTE });
    expect(await run(["profile", "--repo", dir, "--json"], ctx)).toBe(0);
    expect(ctx.out).toHaveLength(1);
    const json = JSON.parse(ctx.out[0] ?? "") as Record<string, unknown>;
    expect(json).toMatchObject({
      repo: "github.com/devleaps/shop",
      tenant: { id: "devleaps", name: "devleaps" },
      node: { id: "team-platform", path: "devleaps.opco-nl.team-platform", kind: "team" },
      matched_by: "repo",
      strict_mode: false,
      version: "3f2c1a9",
      source: "remote",
      fetched_at: "2026-10-17T12:00:00.000Z",
      standards: [
        { name: "python-fastapi", why: { node: "devleaps.opco-nl.team-platform", mode: "extendable" } },
      ],
      skills: [{ name: "tdd-workflow", why: { node: "devleaps", mode: "extendable" } }],
      policies: { bundles: [{ name: "universal" }], default_decision: "ask", exceptions: [] },
      permissions: { allow: [], ask: ["Bash(git push:*)"], deny: ["Bash(terraform apply:*)"] },
      mcp: [{ name: "company-docs", auth: "tempa-device", tools: null }],
      telemetry: { enabled: true, log_prompts: false, log_tool_details: false },
      fail_mode: "ask",
      offline: { allow_tools: ["Read", "Glob", "Grep"], default_decision: "ask" },
    });
    // The bodies are what the agent reads, not what a script needs; the signature is not the developer's business.
    expect(JSON.stringify(json)).not.toContain('"content"');
    expect(json).not.toHaveProperty("signature");
  });

  it("works offline from the cached signed profile and says as of when", async () => {
    const { ctx, cp } = setup();
    const dir = gitRepo(tempDir(), { origin: REMOTE });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    ctx.clock.now += 2 * 3_600_000;
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed", { cause: { code: "ENOTFOUND" } }));
    ctx.out.length = 0;
    expect(await run(["profile", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out[1]).toBe(
      "  Cached     as of 2 hours ago: no fresh profile could be fetched, so this is the one your agent uses now",
    );
    expect(ctx.out).toContain("  Version    3f2c1a9, fetched 2 hours ago, valid for 6 more days");
    expect(ctx.err.at(-1)).toContain("ENOTFOUND");

    ctx.fetch = cp.fetch;
    const before = cp.calls.length;
    ctx.out.length = 0;
    expect(await run(["profile", "--repo", dir, "--offline"], ctx)).toBe(0);
    expect(cp.calls).toHaveLength(before);
    expect(ctx.out[1]).toBe("  Cached     as of 2 hours ago (--offline)");

    ctx.out.length = 0;
    expect(await run(["profile", "--repo", dir, "--offline", "--json"], ctx)).toBe(0);
    expect(JSON.parse(ctx.out[0] ?? "")).toMatchObject({
      source: "cache",
      fetched_at: "2026-10-17T12:00:00.000Z",
    });
  });

  it("exits 1 offline without a cached profile, and says how to get one", async () => {
    const { ctx } = setup();
    const dir = gitRepo(tempDir(), { origin: REMOTE });
    expect(await run(["profile", "--repo", dir, "--offline"], ctx)).toBe(1);
    expect(ctx.err.at(-1)).toBe(
      "tempa: No valid cached profile for this repo. Run 'tempa sync' in the repo when the control plane is reachable.",
    );
  });

  it("names the fail mode closed", async () => {
    const { ctx } = setup({ offline: { allow_tools: ["Read"], default_decision: "deny" } });
    expect(await run(["profile", "--repo", tempDir()], ctx)).toBe(0);
    expect(ctx.out).toContain(
      "Fail mode    closed: when Tempa cannot decide, the call is blocked (Read stays allowed)",
    );
  });

  it("says outside a repo that the default team applies", async () => {
    const { ctx } = setup({}, "default_team");
    expect(await run(["profile", "--repo", tempDir()], ctx)).toBe(0);
    expect(ctx.out[0]).toBe("Tempa profile outside a git repo");
    expect(ctx.out[2]).toBe(
      "             Outside a repo your agent gets your default team's profile (team-platform).",
    );
  });

  it("lists exceptions, commands, agents and MCP tool allowlists", async () => {
    const why = { node: "devleaps", mode: "open" as const, version: "3f2c1a9" };
    const { ctx } = setup({
      commands: [{ name: "ship", content: "x", content_hash: "h1", why }],
      agents: [],
      mcp: [
        {
          name: "github",
          url: "https://mcp.example.com/github",
          auth: "per-user",
          tools: ["search", "get_issue"],
          why,
        },
      ],
      telemetry: { enabled: false, log_prompts: false, log_tool_details: false },
      policies: {
        bundles: [],
        default_decision: "deny",
        allow_external_mcp: true,
        exceptions: [{ tool: "Bash", command: "make deploy", waives: ["no-deploy"], reason: "release", why }],
      },
    });
    expect(await run(["profile", "--repo", tempDir()], ctx)).toBe(0);
    const out = ctx.out.join("\n");
    expect(out).toContain("Commands (1)\n  ship  set by devleaps (open)");
    expect(out).not.toContain("Agents");
    expect(out).toContain("  Policies   none");
    expect(out).toContain("  No match   deny");
    expect(out).toContain("  Exception  make deploy (waives no-deploy: release)");
    expect(out).toContain(
      "  github  https://mcp.example.com/github, you sign in yourself, tools search, get_issue; set by devleaps (open)",
    );
    expect(out).toContain("  Other MCP servers are left to your harness's own permissions");
    expect(out).toContain("Telemetry    off");
  });
});

describe("tempa profile in strict mode (TEMPA-290)", () => {
  function strictSetup() {
    const ctx = testContext();
    ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
    const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
    cp.memberOf = ["devleaps", "acme"];
    cp.registries = { acme: ["github.com/acme/app"], devleaps: ["github.com/devleaps/shop"] };
    cp.strictTenants.add("acme");
    cp.extra["GET /v1/profile"] = (req) => {
      const root = req.headers.get("x-tempa-root-only") === "1";
      const off = { enabled: false, log_prompts: false, log_tool_details: false };
      return {
        json: cp.profileFor(
          req,
          root ? { mcp: [], telemetry: off, node: { id: "devleaps", path: "devleaps", kind: "tenant" } } : {},
        ),
        headers: { "X-Tempa-Node": cp.tenantOf(req), "X-Tempa-Matched-By": root ? "root" : "repo" },
      };
    };
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    seedLogin(ctx, cp, "acme");
    return { ctx, cp };
  }

  it("shows the root profile and says which tenant's top-level rules apply", async () => {
    const { ctx } = strictSetup();
    const dir = gitRepo(tempDir(), { origin: "git@github.com:globex/app.git" });
    expect(await run(["profile", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out.slice(0, 3)).toEqual([
      "Tempa profile for github.com/globex/app",
      "  Team       none: strict mode, so only the top-level rules of tenant devleaps apply",
      expect.stringContaining(
        "github.com/globex/app is not registered in any of your tenants and strict mode is on",
      ),
    ]);
    expect(ctx.out).toContain("  Tenant     devleaps (strict mode: its top-level rules only)");
    expect(ctx.out.join("\n")).toContain("MCP endpoints (0)\n  none");
    expect(ctx.out).toContain("Telemetry    off");
    const json = await (async () => {
      ctx.out.length = 0;
      await run(["profile", "--repo", dir, "--json"], ctx);
      return JSON.parse(ctx.out[0] ?? "") as Record<string, unknown>;
    })();
    expect(json).toMatchObject({ matched_by: "root", strict_mode: true, tenant: { id: "devleaps" } });

    // Offline it is still the root profile, never a team's.
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    ctx.out.length = 0;
    expect(await run(["profile", "--repo", dir, "--offline"], ctx)).toBe(0);
    expect(ctx.out[2]).toBe(
      "  Team       none: strict mode, so only the top-level rules of tenant devleaps apply",
    );
  });
});
