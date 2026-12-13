import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { gunzipSync } from "node:zlib";

import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { FetchFn } from "../src/context.js";
import { ENDPOINT, FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";

const TOKEN = "tct_acme.ci-token-for-tests-only-not-a-real-one";

interface Call {
  method: string;
  url: string;
  headers: Headers;
  body: unknown;
}

type Routes = Record<string, { status?: number; json: unknown }>;

/** A fake tempa-api answering by "METHOD /path" (without the query), recording every call. */
function api(routes: Routes, calls: Call[]): FetchFn {
  return async (input, init) => {
    const url = new URL(input);
    const method = init?.method ?? "GET";
    calls.push({ method, url: input, headers: new Headers(init?.headers), body: init?.body });
    const route = routes[`${method} ${url.pathname}`];
    if (!route) return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
    return new Response(JSON.stringify(route.json), {
      status: route.status ?? 200,
      headers: { "content-type": "application/json" },
    });
  };
}

function configDir(): string {
  const dir = tempDir();
  writeFileSync(join(dir, "tenant.yaml"), "id: acme\nname: Acme\n");
  mkdirSync(join(dir, "standards"));
  writeFileSync(join(dir, "standards", "style.md"), "# Style\n");
  mkdirSync(join(dir, ".git"));
  writeFileSync(join(dir, ".git", "HEAD"), "ref: refs/heads/main\n");
  return dir;
}

const VALID = {
  valid: true,
  errors: 0,
  issues: [],
  files_count: 2,
  against: { id: "v1", ref: "a".repeat(40), source: "git", status: "live" },
  summary: { added: 1, removed: 0, changed: 1 },
  files: [
    {
      path: "standards/style.md",
      status: "added",
      diff: "--- /dev/null\n+++ b/standards/style.md\n+# Style\n",
    },
    { path: "tenant.yaml", status: "changed", diff: "-name: Old\n+name: Acme\n" },
  ],
  semantic: { nodes: { added: [], removed: [], changed: [] } },
};

const INVALID = {
  ...VALID,
  valid: false,
  errors: 1,
  issues: [{ file: "tenant.yaml", line: 2, level: "error", message: "name is required" }],
  semantic: null,
};

function ci(routes: Routes, calls: Call[] = []) {
  return testContext({
    env: { TEMPA_CONFIG_TOKEN: TOKEN, TEMPA_ENDPOINT: ENDPOINT },
    fetch: api(routes, calls),
  });
}

describe("tempa config validate (TEMPA-083)", () => {
  it("sends the folder as a tar.gz with the config token and exits 0 when valid", async () => {
    const calls: Call[] = [];
    const ctx = ci({ "POST /v1/config/uploads/check": { json: VALID } }, calls);
    const dir = configDir();
    expect(await run(["config", "validate", dir], ctx)).toBe(0);
    expect(ctx.out[0]).toBe(
      "The config is valid (2 files; 1 changed, 1 added, 0 removed against live aaaaaaaaaaaa).",
    );
    const [call] = calls;
    expect(call?.url).toBe(`${ENDPOINT}/v1/config/uploads/check`);
    expect(call?.headers.get("authorization")).toBe(`Bearer ${TOKEN}`);
    expect(call?.headers.get("content-type")).toBe("application/gzip");
    const tar = gunzipSync(call?.body as Uint8Array).toString("latin1");
    expect(tar).toContain("tenant.yaml");
    expect(tar).toContain("standards/style.md");
    expect(tar).not.toContain(".git/HEAD");
  });

  it("prints the issues and exits 1 when invalid", async () => {
    const ctx = ci({ "POST /v1/config/uploads/check": { json: INVALID } });
    expect(await run(["config", "validate", configDir()], ctx)).toBe(1);
    expect(ctx.err).toEqual([
      "tenant.yaml:2: error: name is required",
      "tempa: the config is not valid (1 error)",
    ]);
  });

  it("exits 3 when Tempa refuses the token or cannot be reached", async () => {
    const refused = ci({
      "POST /v1/config/uploads/check": { status: 401, json: { detail: "invalid config token" } },
    });
    expect(await run(["config", "validate", configDir()], refused)).toBe(3);
    expect(refused.err[0]).toBe("tempa: invalid config token");
    const down = testContext({
      env: { TEMPA_CONFIG_TOKEN: TOKEN, TEMPA_ENDPOINT: ENDPOINT },
      fetch: async () => {
        throw new TypeError("fetch failed");
      },
    });
    expect(await run(["config", "validate", configDir()], down)).toBe(3);
    expect(down.err[0]).toMatch(/Cannot reach/);
  });

  it("exits 2 on wrong usage and for a folder without tenant.yaml", async () => {
    const ctx = ci({});
    expect(await run(["config", "validate", tempDir()], ctx)).toBe(2);
    expect(ctx.err[0]).toMatch(/not a config folder/);
    expect(await run(["config", "publish"], ctx)).toBe(2);
    expect(await run(["config", "validate", "--draft"], ctx)).toBe(2);
    expect(await run(["config", "validate", "--token", "x"], ctx)).toBe(2);
  });
});

describe("tempa config diff", () => {
  it("prints each file's diff and the summary", async () => {
    const ctx = ci({ "POST /v1/config/uploads/check": { json: VALID } });
    expect(await run(["config", "diff", configDir()], ctx)).toBe(0);
    expect(ctx.out.join("\n")).toContain("+name: Acme");
    expect(ctx.out.join("\n")).toContain("What changes:");
    expect(ctx.out.at(-1)).toBe("1 changed, 1 added, 0 removed against live aaaaaaaaaaaa");
  });
});

describe("tempa config push", () => {
  const draft = { id: "d-1", title: "CI push", valid: true, issues: [] };
  const published = { ...draft, version: { id: "v2", ref: "upload-ref", source: "upload", status: "live" } };

  it("uploads and publishes", async () => {
    const calls: Call[] = [];
    const ctx = ci(
      {
        "POST /v1/config/uploads": { status: 201, json: draft },
        "POST /v1/config/drafts/d-1/publish": { json: published },
      },
      calls,
    );
    expect(await run(["config", "push", configDir(), "--title", "CI push"], ctx)).toBe(0);
    expect(ctx.out).toEqual(["Published: version upload-ref is live."]);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`)).toEqual([
      "POST /v1/config/uploads?filename=config.tar.gz&title=CI+push",
      "POST /v1/config/drafts/d-1/publish",
    ]);
  });

  it("leaves a draft with --draft", async () => {
    const calls: Call[] = [];
    const ctx = ci({ "POST /v1/config/uploads": { status: 201, json: draft } }, calls);
    expect(await run(["config", "push", configDir(), "--draft"], ctx)).toBe(0);
    expect(ctx.out[0]).toMatch(/Draft d-1 "CI push" is ready to review/);
    expect(calls).toHaveLength(1);
  });

  it("publishes nothing when the config is invalid, and exits 1 when the publish is refused", async () => {
    const invalid = ci({
      "POST /v1/config/uploads": { status: 201, json: { ...draft, valid: false, issues: INVALID.issues } },
    });
    expect(await run(["config", "push", configDir()], invalid)).toBe(1);
    expect(invalid.err.at(-1)).toMatch(/nothing was published/);

    const gitMode = ci({
      "POST /v1/config/uploads": { status: 201, json: draft },
      "POST /v1/config/drafts/d-1/publish": {
        status: 409,
        json: { detail: "this tenant's config comes from Git: open a pull request" },
      },
    });
    expect(await run(["config", "push", configDir()], gitMode)).toBe(1);
    expect(gitMode.err[0]).toMatch(/comes from Git/);
  });
});

describe("tempa config with a device login", () => {
  it("uses the device's login when there is no config token", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    cp.extra["POST /v1/config/uploads/check"] = () => ({ status: 200, json: VALID });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    expect(await run(["config", "validate", configDir()], ctx)).toBe(0);
  });

  it("makes, lists and revokes config tokens as a platform owner", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    const meta = {
      id: "t-1",
      name: "gitlab-ci",
      prefix: "tct_acme.abcd",
      state: "active",
      expires_at: "2027-01-31T00:00:00+00:00",
      last_used_at: null,
    };
    cp.extra["POST /v1/tenant/config-tokens"] = () => ({
      status: 201,
      json: { token: TOKEN, config_token: meta },
    });
    cp.extra["GET /v1/tenant/config-tokens"] = () => ({ status: 200, json: { tokens: [meta] } });
    cp.extra["POST /v1/tenant/config-tokens/t-1/revoke"] = () => ({
      status: 200,
      json: { config_token: { ...meta, state: "revoked" } },
    });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    expect(await run(["config", "token", "create", "--name", "gitlab-ci", "--days", "90"], ctx)).toBe(0);
    expect(ctx.out).toEqual([TOKEN]);
    expect(ctx.err[0]).toMatch(/TEMPA_CONFIG_TOKEN: it is not shown again/);
    expect(await run(["config", "token", "list"], ctx)).toBe(0);
    expect(ctx.out[1]).toMatch(/^t-1 {2}gitlab-ci {2}tct_acme.abcd… {2}active/);
    expect(await run(["config", "token", "revoke", "t-1"], ctx)).toBe(0);
    expect(await run(["config", "token", "create"], ctx)).toBe(2);
  });
});
