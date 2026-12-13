import { execFileSync } from "node:child_process";
import { cpSync, mkdirSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { gunzipSync } from "node:zlib";

import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { FetchFn } from "../src/context.js";
import { filesOf, tarGz } from "../src/tar.js";
import type { FakeRequest } from "./helpers.js";
import { ENDPOINT, FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";

const PACK = join(import.meta.dirname, "..", "..", "api", "tests", "fixtures", "packs", "python-basics");

interface Captured {
  url: string;
  method: string;
  headers: Headers;
  body: Uint8Array;
}

function capture(status: number, json: unknown, calls: Captured[]): FetchFn {
  return async (input, init) => {
    calls.push({
      url: input,
      method: init?.method ?? "GET",
      headers: new Headers(init?.headers),
      body: init?.body as Uint8Array,
    });
    return new Response(JSON.stringify(json), { status, headers: { "content-type": "application/json" } });
  };
}

/** The entries of a tar.gz: name (with ustar prefix), mode and content. */
function untar(archive: Uint8Array): { name: string; mode: number; data: string }[] {
  const tar = gunzipSync(archive);
  const out: { name: string; mode: number; data: string }[] = [];
  const text = (from: number, len: number) =>
    tar
      .subarray(from, from + len)
      .toString("utf8")
      .replace(/\0.*$/s, "");
  for (let at = 0; at + 512 <= tar.length;) {
    if (tar.subarray(at, at + 512).every((b) => b === 0)) break;
    const size = parseInt(text(at + 124, 12), 8);
    const prefix = text(at + 345, 155);
    const name = prefix ? `${prefix}/${text(at, 100)}` : text(at, 100);
    // The checksum: the header's bytes with the checksum field as spaces.
    const header = Buffer.from(tar.subarray(at, at + 512));
    const stored = parseInt(text(at + 148, 8), 8);
    header.fill(0x20, 148, 156);
    expect(header.reduce((a, b) => a + b, 0)).toBe(stored);
    out.push({ name, mode: parseInt(text(at + 100, 8), 8), data: text(at + 512, size) });
    at += 512 + Math.ceil(size / 512) * 512;
  }
  return out;
}

describe("tar.gz writer", () => {
  it("writes the pack's files as ustar entries tar reads", () => {
    const archive = tarGz(filesOf(PACK));
    const entries = untar(archive);
    expect(entries.map((e) => e.name)).toEqual([
      "README.md",
      "agents/reviewer.md",
      "commands/review.md",
      "mcp/sentry.yaml",
      "pack.yaml",
      "policies/python_uv/uv.rego",
      "skills/tdd-workflow/SKILL.md",
      "skills/tdd-workflow/checklist.md",
      "standards/python-style.md",
    ]);
    expect(entries.find((e) => e.name === "pack.yaml")?.data).toMatch(/^id: python-basics/);
    const dir = tempDir();
    writeFileSync(join(dir, "pack.tar.gz"), archive);
    const listed = execFileSync("tar", ["-tzf", join(dir, "pack.tar.gz")], { encoding: "utf8" });
    expect(listed.trim().split("\n")).toHaveLength(9);
  });

  it("keeps long paths with the ustar prefix and the executable bit", () => {
    const long = `${"a".repeat(80)}/${"b".repeat(80)}/run.sh`;
    const [entry] = untar(tarGz([{ path: long, data: new TextEncoder().encode("x"), executable: true }]));
    expect(entry).toMatchObject({ name: long, mode: 0o755, data: "x" });
  });

  it("refuses links", () => {
    const dir = tempDir();
    cpSync(PACK, dir, { recursive: true });
    symlinkSync("/etc/passwd", join(dir, "standards", "secret.md"));
    expect(() => filesOf(dir)).toThrow(/standards\/secret.md: a symbolic link/);
  });
});

describe("tempa library publish", () => {
  it("uploads the folder with the operator's token", async () => {
    const calls: Captured[] = [];
    const ctx = testContext({
      env: { TEMPA_OPERATOR_TOKEN: "op-token" },
      fetch: capture(
        201,
        { pack: "python-basics", version: "1.1.0", file_count: 9, visibility: "private", created: true },
        calls,
      ),
    });
    const code = await run(
      [
        "library",
        "publish",
        PACK,
        "--endpoint",
        ENDPOINT,
        "--visibility",
        "private",
        "--forbid",
        "acme,globex",
      ],
      ctx,
    );
    expect(code).toBe(0);
    expect(ctx.out).toEqual(["Published python-basics 1.1.0 (9 files, private)."]);
    const [call] = calls;
    expect(call?.method).toBe("POST");
    expect(call?.url).toBe(
      `${ENDPOINT}/v1/operator/library/packs?visibility=private&forbid=acme&forbid=globex`,
    );
    expect(call?.headers.get("authorization")).toBe("Bearer op-token");
    expect(call?.headers.get("content-type")).toBe("application/gzip");
    expect(untar(call?.body as Uint8Array)).toHaveLength(9);
  });

  it("says when the version is there already", async () => {
    const ctx = testContext({
      env: { TEMPA_OPERATOR_TOKEN: "op-token" },
      fetch: capture(
        200,
        { pack: "p", version: "1.0.0", file_count: 1, visibility: "public", created: false },
        [],
      ),
    });
    expect(await run(["library", "publish", PACK, "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(ctx.out[0]).toMatch(/published already/);
  });

  it("prints the validator's issues", async () => {
    const detail = {
      message: "the pack is not valid: policies/x/a.rego:1: error: bad",
      issues: [{ file: "policies/x/a.rego", line: 1, level: "error", message: "bad" }],
    };
    const ctx = testContext({ env: { TEMPA_OPERATOR_TOKEN: "t" }, fetch: capture(422, { detail }, []) });
    expect(await run(["library", "publish", PACK, "--endpoint", ENDPOINT], ctx)).toBe(1);
    expect(ctx.err).toEqual(["policies/x/a.rego:1: error: bad", `tempa: ${detail.message}`]);
  });

  it("needs an operator token, a pack folder and the right arguments", async () => {
    const noToken = testContext();
    expect(await run(["library", "publish", PACK], noToken)).toBe(1);
    expect(noToken.err[0]).toMatch(/TEMPA_OPERATOR_TOKEN/);

    const empty = tempDir();
    mkdirSync(join(empty, "standards"));
    const notAPack = testContext({ env: { TEMPA_OPERATOR_TOKEN: "t" } });
    expect(await run(["library", "publish", empty], notAPack)).toBe(1);
    expect(notAPack.err[0]).toMatch(/no pack.yaml/);

    const usage = testContext({ env: { TEMPA_OPERATOR_TOKEN: "t" } });
    expect(await run(["library", "push", PACK], usage)).toBe(2);
    expect(await run(["library", "publish", PACK, "--visibility", "partner_clients"], usage)).toBe(2);

    const forbidden = testContext({
      env: { TEMPA_OPERATOR_TOKEN: "t" },
      fetch: capture(403, { detail: "only the installation's operators may do this" }, []),
    });
    expect(await run(["library", "publish", PACK, "--endpoint", ENDPOINT], forbidden)).toBe(1);
    expect(forbidden.err[0]).toMatch(/403 .*only the installation's operators/);
  });
});

describe("tempa library publish --partner", () => {
  function partnerSetup(status = 201, json: unknown = undefined) {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    cp.memberOf = ["devleaps", "acme"];
    cp.extra["POST /v1/partner/library/packs"] = () => ({
      status,
      json: json ?? {
        pack: "python-basics",
        version: "1.1.0",
        file_count: 9,
        visibility: "partner_clients",
        created: true,
      },
    });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    seedLogin(ctx, cp, "acme");
    return { ctx, cp };
  }

  it("uploads with the partner admin's own login, no operator token", async () => {
    const { ctx, cp } = partnerSetup();
    const code = await run(["library", "publish", "--partner", PACK, "--forbid", "globex"], ctx);
    expect(code).toBe(0);
    expect(ctx.out).toEqual(["Published python-basics 1.1.0 (9 files, partner_clients)."]);
    const [call] = cp.calls.filter((c) => c.url.pathname === "/v1/partner/library/packs");
    expect(call?.url.search).toBe("?forbid=globex");
    expect(call?.headers.get("content-type")).toBe("application/gzip");
    expect(cp.tenantOf(call as FakeRequest)).toBe("devleaps");
  });

  it("uses the login of the tenant it is told", async () => {
    const { ctx, cp } = partnerSetup();
    const args = ["library", "publish", "--partner", PACK, "--tenant", "acme", "--visibility", "private"];
    expect(await run(args, ctx)).toBe(0);
    const [call] = cp.calls.filter((c) => c.url.pathname === "/v1/partner/library/packs");
    expect(call?.url.searchParams.get("visibility")).toBe("private");
    expect(cp.tenantOf(call as FakeRequest)).toBe("acme");
  });

  it("refuses public and operator-only arguments, and prints the server's refusal", async () => {
    const { ctx } = partnerSetup();
    expect(await run(["library", "publish", "--partner", PACK, "--visibility", "public"], ctx)).toBe(2);
    expect(await run(["library", "publish", PACK, "--tenant", "acme"], testContext())).toBe(2);
    const denied = partnerSetup(403, { detail: "you need the partner_admin role on your tenant" });
    expect(await run(["library", "publish", "--partner", PACK], denied.ctx)).toBe(1);
    expect(denied.ctx.err[0]).toMatch(/403 .*partner_admin/);
  });

  it("needs a login", async () => {
    const ctx = testContext();
    expect(await run(["library", "publish", "--partner", PACK], ctx)).toBe(1);
    expect(ctx.err.join("\n")).toMatch(/tempa login/);
  });
});
