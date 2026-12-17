import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";

import { DEFAULT_REPO_KEY, cacheDir } from "../src/cache.js";
import { run } from "../src/cli.js";
import { discoveryCachePath } from "../src/discovery.js";
import type { Profile } from "../src/generated/index.js";
import { SignatureError } from "../src/signature.js";
import { NoProfileError, parseDuration, repoContext, syncProfile } from "../src/sync.js";
import type { FakeRequest } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import {
  TEST_PAIR,
  TEST_SIGNING_KEY,
  endorse,
  gitRepo,
  makeProfile,
  newKeyPair,
  publicKeyOf,
} from "./profiles.js";

function setup(
  profileFor: (req: FakeRequest) => Profile | { status: number; json: unknown } = () => makeProfile(ctx0()),
) {
  const ctx = testContext();
  current = ctx;
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = (req) => {
    const p = profileFor(req);
    if ("status" in p && typeof p.status === "number") return p as { status: number; json: unknown };
    return { json: p, headers: { "X-Tempa-Node": "team-platform", "X-Tempa-Matched-By": "repo" } };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  return { ctx, cp };
}
let current: ReturnType<typeof testContext> | undefined;
const ctx0 = () => current?.clock.now ?? Date.now();

function profileCalls(cp: FakeControlPlane) {
  return cp.calls.filter((c) => c.url.pathname === "/v1/profile");
}

describe("repo resolution", () => {
  it("reads origin of a git repo, else the first remote", () => {
    const a = gitRepo(tempDir(), {
      upstream: "git@github.com:Other/x.git",
      origin: "git@github.com:Devleaps/Shop.git",
    });
    expect(repoContext(a)).toMatchObject({
      remote: "git@github.com:Devleaps/Shop.git",
      repo: "github.com/devleaps/shop",
      key: "github.com/devleaps/shop",
    });
    const b = gitRepo(tempDir(), { upstream: "https://github.com/Devleaps/x" });
    expect(repoContext(b).repo).toBe("github.com/devleaps/x");
    const sub = join(a, "src", "deep");
    mkdirSync(sub, { recursive: true });
    expect(repoContext(sub).git?.root).toBe(repoContext(a).git?.root);
  });

  it("uses the default team key outside git and without remotes", () => {
    expect(repoContext(tempDir())).toMatchObject({ remote: null, repo: null, key: DEFAULT_REPO_KEY });
    expect(repoContext(tempDir()).git).toBeUndefined();
    expect(repoContext(gitRepo(tempDir())).key).toBe(DEFAULT_REPO_KEY);
  });
});

describe("syncProfile", () => {
  it("fetches with the raw remote, verifies and caches under sha256(repo key)", async () => {
    const { ctx, cp } = setup();
    const repo = repoContext(gitRepo(tempDir(), { origin: "git@github.com:Devleaps/Shop.git" }));
    const result = await syncProfile(ctx, repo);
    expect(result.source).toBe("remote");
    const call = profileCalls(cp)[0];
    expect(call?.url.searchParams.get("harness")).toBe("claude-code");
    expect(call?.url.searchParams.get("repo")).toBe("git@github.com:Devleaps/Shop.git");
    const hash = createHash("sha256").update("github.com/devleaps/shop").digest("hex");
    expect(result.dir).toBe(join(ctx.tempaHome, "cache", hash));
    const meta = JSON.parse(readFileSync(join(result.dir, "meta.json"), "utf8"));
    expect(meta).toMatchObject({
      repo_key: "github.com/devleaps/shop",
      node: "team-platform",
      matched_by: "repo",
      profile_version: "3f2c1a9",
    });
    expect(JSON.parse(readFileSync(join(result.dir, "profile.json"), "utf8")).signature.key_id).toBe(
      "test-key",
    );
    expect(existsSync(discoveryCachePath(ctx, cp.endpoint))).toBe(true); // one file per endpoint (TEMPA-113)
  });

  it("asks for the default team profile outside git", async () => {
    const { ctx, cp } = setup();
    const result = await syncProfile(ctx, repoContext(tempDir()));
    expect(profileCalls(cp)[0]?.url.searchParams.has("repo")).toBe(false);
    expect(result.dir).toBe(cacheDir(ctx, DEFAULT_REPO_KEY));
  });

  it("refuses a profile with a bad signature and does not cache it", async () => {
    const { ctx } = setup(() => ({ ...makeProfile(ctx0()), version: "tampered" }));
    const repo = repoContext(tempDir());
    await expect(syncProfile(ctx, repo)).rejects.toBeInstanceOf(SignatureError);
    expect(existsSync(join(cacheDir(ctx, repo.key), "profile.json"))).toBe(false);
  });

  it("refuses a profile signed with a key the control plane does not publish", async () => {
    const rogue = newKeyPair("rogue");
    const { ctx, cp } = setup(() => makeProfile(ctx0(), {}, rogue));
    await expect(syncProfile(ctx, repoContext(tempDir()))).rejects.toThrow(/unknown key rogue/);
    // it looked at the discovery document again before giving up
    expect(cp.calls.filter((c) => c.url.pathname === "/.well-known/tempa.json")).toHaveLength(2);
  });

  /** The fresh profile is refused: the sync keeps the cached one and says why. */
  async function expectRefused(sync: ReturnType<typeof syncProfile>, why: RegExp): Promise<void> {
    const result = await sync;
    expect(result.source).toBe("cache");
    expect(result.remoteError?.message).toMatch(why);
    expect(result.profile.signature?.key_id).toBe(TEST_SIGNING_KEY.key_id);
  }

  it("takes a rotated key only when a pinned key vouches for it (TEMPA-237)", async () => {
    const next = newKeyPair("k-2026-11");
    let rotated = false;
    const { ctx, cp } = setup(() => makeProfile(ctx0(), {}, rotated ? next : undefined));
    const repo = repoContext(tempDir());
    await syncProfile(ctx, repo); // pins the published test key
    rotated = true;
    cp.keys = [TEST_SIGNING_KEY, publicKeyOf(next)];
    // Published, but nothing pinned vouches for it: refused.
    await expectRefused(syncProfile(ctx, repo), /no key pinned at login vouches for/);
    // An endorsement by a key that is not pinned does not count either.
    const stranger = newKeyPair("stranger");
    cp.endorsements = [endorse(next, stranger)];
    await expectRefused(syncProfile(ctx, repo), /no key pinned at login vouches for/);
    // Signed by the old (pinned) key: accepted and pinned.
    cp.endorsements = [endorse(next, TEST_PAIR)];
    const result = await syncProfile(ctx, repo);
    expect(result.profile.signature?.key_id).toBe("k-2026-11");
    cp.endorsements = [];
    expect((await syncProfile(ctx, repo)).profile.signature?.key_id).toBe("k-2026-11");
  });

  it("refuses an unknown key that the discovery document names, even after a refetch (TEMPA-237)", async () => {
    const evil = newKeyPair("evil");
    let swapped = false;
    const { ctx, cp } = setup(() => makeProfile(ctx0(), {}, swapped ? evil : undefined));
    const repo = repoContext(tempDir());
    await syncProfile(ctx, repo);
    swapped = true;
    cp.keys = [publicKeyOf(evil)];
    await expectRefused(syncProfile(ctx, repo), /vouches for/);
  });

  it("refuses a profile signed for another tenant or another repo (TEMPA-237)", async () => {
    const { ctx } = setup(() => makeProfile(ctx0(), { tenant: { id: "initech", name: "Initech" } }));
    await expect(syncProfile(ctx, repoContext(tempDir()))).rejects.toThrow(
      "The profile is signed for tenant initech, not devleaps",
    );
    const other = setup(() => makeProfile(ctx0(), { repo: "github.com/devleaps/other" }));
    const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    await expect(syncProfile(other.ctx, repoContext(dir))).rejects.toThrow(
      "The profile is signed for github.com/devleaps/other, not github.com/devleaps/shop",
    );
  });

  it("serves a fresh cache without the network, and falls back to it when unreachable", async () => {
    const { ctx, cp } = setup();
    const repo = repoContext(tempDir());
    await syncProfile(ctx, repo);
    const warm = await syncProfile(ctx, repo, { maxAgeMs: 15 * 60_000 });
    expect(warm.source).toBe("cache");
    expect(profileCalls(cp)).toHaveLength(1);

    ctx.fetch = () => Promise.reject(new TypeError("fetch failed", { cause: { code: "ENOTFOUND" } }));
    ctx.clock.now += 3600_000;
    const offline = await syncProfile(ctx, repo, { maxAgeMs: 60_000 });
    expect(offline.source).toBe("cache");
    expect(offline.remoteError?.message).toContain("ENOTFOUND");
  });

  it("keeps and serves the cache when the control plane answers 429 (rate limit)", async () => {
    let limited = false;
    const { ctx } = setup(() =>
      limited ? { status: 429, json: { detail: "Too many requests" } } : makeProfile(ctx0()),
    );
    const repo = repoContext(tempDir());
    const first = await syncProfile(ctx, repo);
    limited = true;
    ctx.clock.now += 3600_000;
    const result = await syncProfile(ctx, repo, { maxAgeMs: 60_000 });
    expect(result.source).toBe("cache");
    expect(result.profile.version).toBe(first.profile.version);
    expect(result.remoteError?.message).toContain("429");
    // The cache is still there for the next session.
    expect((await syncProfile(ctx, repo, { offline: true })).source).toBe("cache");
  });

  it("never uses an expired cache", async () => {
    const { ctx } = setup();
    const repo = repoContext(tempDir());
    await syncProfile(ctx, repo);
    ctx.clock.now += 8 * 86_400_000;
    await expect(syncProfile(ctx, repo, { offline: true })).rejects.toBeInstanceOf(NoProfileError);
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    await expect(syncProfile(ctx, repo)).rejects.toThrow(/Cannot reach/);
  });

  it("rejects a cache file that was edited on disk", async () => {
    const { ctx } = setup();
    const repo = repoContext(tempDir());
    const first = await syncProfile(ctx, repo);
    const path = join(first.dir, "profile.json");
    const edited = JSON.parse(readFileSync(path, "utf8")) as Profile;
    edited.policies.default_decision = "allow";
    const { writeFileSync } = await import("node:fs");
    writeFileSync(path, JSON.stringify(edited));
    await expect(syncProfile(ctx, repo, { offline: true })).rejects.toBeInstanceOf(NoProfileError);
  });

  it("surfaces a 503 when no config is published", async () => {
    const { ctx } = setup(() => ({
      status: 503,
      json: { detail: "no config version has been published yet" },
    }));
    await expect(syncProfile(ctx, repoContext(tempDir()))).rejects.toThrow(/503.*no config version/);
  });

  it("parses sync intervals", () => {
    expect(parseDuration("15m")).toBe(900_000);
    expect(parseDuration("1h")).toBe(3_600_000);
    expect(parseDuration("7d")).toBe(604_800_000);
    expect(parseDuration("soon")).toBeUndefined();
  });
});

describe("tempa sync", () => {
  /** Neither a signing key id nor an ISO time: the developer reads this (TEMPA-258). */
  function expectReadable(lines: string[]): void {
    const text = lines.join("\n");
    expect(text).not.toContain("test-key");
    expect(text).not.toMatch(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/);
  }

  it("prints the team, the counts and what changed since the last sync (TEMPA-258)", async () => {
    let profile: Partial<Profile> = {};
    const { ctx } = setup(() => makeProfile(ctx0(), profile));
    const dir = gitRepo(tempDir(), { origin: "https://github.com/Devleaps/shop" });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out).toEqual([
      "Synced github.com/devleaps/shop for team-platform, the team this repo belongs to",
      "1 standard, 1 skill, 1 policy, 1 MCP server",
      "First sync for this repo.",
      "Files in the repo: 3 written",
    ]);
    expectReadable([...ctx.out, ...ctx.err]);

    ctx.out.length = 0;
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out).toEqual([
      "Synced github.com/devleaps/shop for team-platform, the team this repo belongs to",
      "1 standard, 1 skill, 1 policy, 1 MCP server",
      "No changes to guardrails, skills or MCP servers since the last sync.",
      "Files in the repo: up to date",
    ]);

    const why = { node: "devleaps", mode: "open" as const, version: "3f2c1a9" };
    profile = {
      skills: [],
      commands: [{ name: "deploy", content: "Deploy it.", content_hash: "h-deploy", why }],
    };
    ctx.out.length = 0;
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out.slice(0, 4)).toEqual([
      "Synced github.com/devleaps/shop for team-platform, the team this repo belongs to",
      "1 standard, 0 skills, 1 command, 1 policy, 1 MCP server",
      "Changes since the last sync:",
      "  skills, commands and agents: +deploy, -tdd-workflow",
    ]);
    expectReadable([...ctx.out, ...ctx.err]);
  });

  it("exits 1 and says so, without an ISO time, when it had to use the cache", async () => {
    const { ctx } = setup();
    const dir = tempDir();
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    ctx.clock.now += 3 * 60_000;
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    expect(await run(["sync", "--repo", dir], ctx)).toBe(1);
    expect(ctx.err.at(-1)).toMatch(/^tempa: using the cached profile from 3 minutes ago: /);
    expectReadable([...ctx.out, ...ctx.err]);
  });
});

// --- timing against a real local HTTP server ---------------------------------------------------------------

describe("performance", () => {
  let close: (() => void) | undefined;
  afterEach(() => close?.());

  it("syncs in under 1 s, warm or cold, with a real git repo and a local server", async () => {
    const ctx = testContext({ fetch: (input, init) => fetch(input, init), now: () => Date.now() });
    const cp = new FakeControlPlane({ now: Date.now() }, "http://127.0.0.1:0", [TEST_SIGNING_KEY]);
    const server = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (c: Buffer) => chunks.push(c));
      req.on("end", async () => {
        const headers: Record<string, string> = {};
        for (const [k, v] of Object.entries(req.headers)) if (typeof v === "string") headers[k] = v;
        const r = await cp.fetch(`${endpoint}${req.url}`, {
          method: req.method,
          headers,
          ...(chunks.length ? { body: Buffer.concat(chunks).toString() } : {}),
        });
        res.writeHead(r.status, Object.fromEntries(r.headers.entries()));
        res.end(await r.text());
      });
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    close = () => server.close();
    const endpoint = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    (cp as { endpoint: string }).endpoint = endpoint;
    cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(Date.now()) });
    seedLogin(ctx, cp);
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });

    let t = performance.now();
    const cold = await syncProfile(ctx, repoContext(repo));
    const coldMs = performance.now() - t;
    expect(cold.source).toBe("remote");

    t = performance.now();
    const warm = await syncProfile(ctx, repoContext(repo), { maxAgeMs: 900_000 });
    const warmMs = performance.now() - t;
    expect(warm.source).toBe("cache");

    expect(coldMs).toBeLessThan(1000);
    expect(warmMs).toBeLessThan(1000);
  });
});
