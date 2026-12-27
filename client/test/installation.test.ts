// The installation ID: made once, kept across logout, the same for processes that start together.
import { spawn } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { loadCredentials } from "../src/credentials.js";
import { installationId, installationIdPath } from "../src/installation.js";
import { ENDPOINT, FakeControlPlane, expectMode, tempDir, testContext } from "./helpers.js";

const RANDOM_UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function codeRequests(cp: FakeControlPlane) {
  return cp.calls.filter((c) => c.url.pathname === "/v1/device/code");
}

describe("the installation ID", () => {
  it("is a random UUID in a private file, made once", () => {
    const ctx = testContext();
    const id = installationId(ctx);
    expect(id).toMatch(RANDOM_UUID);
    expect(installationId(ctx)).toBe(id);
    expect(readFileSync(installationIdPath(ctx), "utf8")).toBe(`${id}\n`);
    expectMode(installationIdPath(ctx), 0o600);
    expectMode(ctx.tempaHome, 0o700);
    expect(readdirSync(ctx.tempaHome)).toEqual(["installation-id"]); // no temp file left
    expect(installationId(testContext())).not.toBe(id); // not derived from the machine
  });

  it("replaces a damaged file", () => {
    const ctx = testContext();
    mkdirSync(ctx.tempaHome, { recursive: true });
    writeFileSync(installationIdPath(ctx), "my-laptop\n");
    const id = installationId(ctx);
    expect(id).toMatch(RANDOM_UUID);
    expect(installationId(ctx)).toBe(id);
  });

  it.skipIf(process.platform === "win32" || process.getuid?.() === 0)(
    "is left out when the home cannot be written",
    () => {
      const ctx = testContext();
      mkdirSync(ctx.home, { recursive: true });
      chmodSync(ctx.home, 0o500);
      try {
        expect(installationId(ctx)).toBeUndefined();
      } finally {
        chmodSync(ctx.home, 0o700);
      }
    },
  );

  it("goes with the login and survives logout", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    ctx.fetch = cp.fetch;
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(await run(["logout"], ctx)).toBe(0);
    expect(loadCredentials(ctx)).toBeUndefined();
    expect(existsSync(installationIdPath(ctx))).toBe(true);
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    const sent = codeRequests(cp).map((c) => c.form.get("installation_id"));
    expect(sent).toEqual([installationId(ctx), installationId(ctx)]);
    expect(sent[0]).toMatch(RANDOM_UUID);
  });

  it("is the same for processes that make it at once", { timeout: 60_000 }, async () => {
    const dir = tempDir();
    const script = join(dir, "print-id.mjs");
    await build({
      stdin: {
        contents: `import { installationId } from "./installation.ts";
          while (Date.now() < Number(process.argv[3]));
          console.log(installationId({ tempaHome: process.argv[2] }));`,
        resolveDir: fileURLToPath(new URL("../src", import.meta.url)),
        loader: "ts",
      },
      bundle: true,
      platform: "node",
      format: "esm",
      outfile: script,
    });
    const at = String(Date.now() + 1500); // every process waits for the same moment
    const print = () =>
      new Promise<string>((resolve, reject) => {
        const child = spawn(process.execPath, [script, join(dir, "home"), at]);
        let out = "";
        child.stdout.on("data", (chunk: Buffer) => (out += chunk.toString()));
        child.on("error", reject);
        child.on("close", () => resolve(out.trim()));
      });
    const ids = await Promise.all(Array.from({ length: 12 }, print));
    expect(ids[0]).toMatch(RANDOM_UUID);
    expect(new Set(ids).size).toBe(1);
  });
});
