import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { cliPathFile, nodePathFile, rememberRuntime } from "../src/runtime.js";
import { testContext } from "./helpers.js";
import {
  TARGETS,
  binaryName,
  checksumLine,
  hostTarget,
  packageDirs,
  sbom,
  seaConfig,
  supportsBuildSea,
} from "../sea/build.js";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));

describe("the standalone binary (TEMPA-112)", () => {
  it("names a binary per platform as the launcher looks for it", () => {
    expect(TARGETS).toEqual(["darwin-arm64", "darwin-x64", "linux-x64", "linux-arm64", "win-x64"]);
    expect(hostTarget("darwin", "arm64")).toBe("darwin-arm64");
    expect(hostTarget("linux", "x64")).toBe("linux-x64");
    expect(hostTarget("win32", "x64")).toBe("win-x64");
    expect(hostTarget("win32", "arm64")).toBeUndefined();
    expect(hostTarget("freebsd", "x64")).toBeUndefined();
    expect(binaryName("linux-arm64")).toBe("tempa-linux-arm64");
    expect(binaryName("win-x64")).toBe("tempa-win-x64.exe");
  });

  it("builds with Node's own --build-sea, from 25.5 on", () => {
    expect(supportsBuildSea("v25.5.0")).toBe(true);
    expect(supportsBuildSea("v26.1.0")).toBe(true);
    expect(supportsBuildSea("v25.4.9")).toBe(false);
    expect(supportsBuildSea("v22.9.0")).toBe(false);
    expect(seaConfig("/b/tempa.cjs", "/b/tempa-linux-x64")).toEqual({
      main: "/b/tempa.cjs",
      output: "/b/tempa-linux-x64",
      disableExperimentalSEAWarning: true,
      useCodeCache: false,
      useSnapshot: false,
    });
  });

  it("writes checksums that sha256sum -c reads", () => {
    expect(checksumLine("ab".repeat(32), "tempa-linux-x64")).toBe(`${"ab".repeat(32)}  tempa-linux-x64`);
  });

  it("finds each bundled package once, through pnpm's layout and scopes", () => {
    expect(
      packageDirs([
        "src/main.ts",
        "/r/node_modules/.pnpm/zod@4.6.7/node_modules/zod/v4/core/core.js",
        "/r/node_modules/.pnpm/zod@4.6.7/node_modules/zod/index.js",
        "C:\\r\\node_modules\\@modelcontextprotocol\\sdk\\dist\\esm\\server\\index.js",
      ]),
    ).toEqual([
      "/r/node_modules/.pnpm/zod@4.6.7/node_modules/zod",
      "C:/r/node_modules/@modelcontextprotocol/sdk",
    ]);
  });

  it("describes the binary as a CycloneDX SBOM with the Node inside", () => {
    const bom = sbom({
      version: "0.2.0",
      target: "linux-x64",
      nodeVersion: "v26.1.0",
      packages: [
        { name: "zod", version: "4.6.7", license: "MIT" },
        { name: "@modelcontextprotocol/sdk", version: "1.32.1" },
        { name: "zod", version: "4.6.7", license: "MIT" },
      ],
      timestamp: "2026-11-03T12:00:00.000Z",
      serialNumber: "urn:uuid:00000000-0000-4000-8000-000000000000",
    });
    expect(bom).toMatchObject({
      bomFormat: "CycloneDX",
      specVersion: "1.5",
      metadata: { component: { name: "tempa", version: "0.2.0", purl: "pkg:npm/%40devleaps/tempa@0.2.0" } },
    });
    expect(bom.components).toEqual([
      {
        type: "library",
        name: "@modelcontextprotocol/sdk",
        version: "1.32.1",
        purl: "pkg:npm/%40modelcontextprotocol/sdk@1.32.1",
      },
      {
        type: "library",
        name: "zod",
        version: "4.6.7",
        purl: "pkg:npm/zod@4.6.7",
        licenses: [{ expression: "MIT" }],
      },
      { type: "platform", name: "node", version: "26.1.0", purl: "pkg:generic/node@26.1.0" },
    ]);
  });
});

describe("the CLI inside the binary (TEMPA-112)", () => {
  it("never records the binary as node-path or cli-path for the launcher", () => {
    const ctx = testContext({ runtime: { node: "/opt/tempa/tempa-linux-x64", standalone: true } });
    rememberRuntime(ctx);
    expect(existsSync(nodePathFile(ctx))).toBe(false);
    expect(existsSync(cliPathFile(ctx))).toBe(false);
    rememberRuntime({ ...ctx, runtime: { node: process.execPath, cli: "/opt/tempa/tempa.js" } });
    expect(readFileSync(nodePathFile(ctx), "utf8")).toBe(`${process.execPath}\n`);
  });
});

describe("the build-binaries workflow (TEMPA-112)", () => {
  const workflow = readFileSync(join(repoRoot, ".github/workflows/build-binaries.yml"), "utf8");

  it("builds every target on its own platform, on dispatch or a CLI tag", () => {
    expect(workflow).toContain("workflow_dispatch:");
    expect(workflow).toContain('tags: ["cli-v*"]');
    for (const target of TARGETS) expect(workflow).toContain(`target: ${target},`);
    expect(workflow).toContain('node client/build-sea.mjs build --target "$TARGET"');
    expect(workflow).toContain("node client/build-sea.mjs checksums dist/sea");
  });

  it("publishes nothing: read-only, artifacts in the run only", () => {
    expect(workflow).toMatch(/permissions:\n {2}contents: read\n/);
    expect(workflow).not.toMatch(/contents: write|packages: write|gh release|softprops|npm publish|git push/);
    expect(workflow).toContain("actions/upload-artifact@");
    expect(workflow).toContain("persist-credentials: false");
    // A job that can hold signing keys runs only actions pinned to a commit.
    const uses = [...workflow.matchAll(/uses: (\S+)/g)].map((m) => m[1]);
    expect(uses.length).toBeGreaterThan(0);
    for (const action of uses) expect(action).toMatch(/@[0-9a-f]{40}$/);
  });

  it("signs and notarises only when the secrets exist, and never writes a key into the repo", () => {
    expect(workflow).toContain("if: runner.os == 'macOS' && env.MACOS_SIGNING == 'true'");
    // A pull request never signs, whatever secrets exist.
    for (const flag of ["MACOS_SIGNING", "MACOS_NOTARY", "WINDOWS_SIGNING"])
      expect(workflow).toContain(`${flag}: \${{ github.event_name != 'pull_request' && secrets.`);
    expect(workflow).toContain("env.MACOS_SIGNING == 'true' && env.MACOS_NOTARY == 'true'");
    expect(workflow).toContain("if: runner.os == 'Windows' && env.WINDOWS_SIGNING == 'true'");
    // Secrets reach the steps only through env (a value, or a yes/no flag), never interpolated into a script.
    const leaked = workflow
      .split("\n")
      .filter(
        (l) => l.includes("secrets.") && !/^\s+[A-Z0-9_]+: \$\{\{ (github\.event_name|secrets\.)/.test(l),
      );
    expect(leaked).toEqual([]);
    expect(workflow).toContain('>"$RUNNER_TEMP/signing.p12"');
  });
});
