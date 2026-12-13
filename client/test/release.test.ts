import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function read(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("release", () => {
  it("publishes @devleaps/tempa to GitHub Packages", () => {
    const pkg = JSON.parse(read("../package.json")) as {
      name: string;
      publishConfig: { registry: string };
      bin: Record<string, string>;
      files: string[];
    };
    expect(pkg.name).toBe("@devleaps/tempa");
    expect(pkg.publishConfig.registry).toBe("https://npm.pkg.github.com");
    expect(pkg.bin.tempa).toBe("dist/tempa.js");
    expect(pkg.files).toEqual(["dist"]);
  });

  // Devleaps' release workflow; the public tree leaves it out (scripts/public-exclude.txt, TEMPA-327).
  const workflowPath = new URL("../../.github/workflows/release-cli.yml", import.meta.url);
  it.skipIf(!existsSync(workflowPath))("runs the release workflow on cli-v* tags", () => {
    const workflow = readFileSync(workflowPath, "utf8");
    expect(workflow).toMatch(/tags: \["cli-v\*"\]/);
    expect(workflow).toContain("packages: write");
    expect(workflow).toContain("pnpm --filter @devleaps/tempa publish");
  });
});
