import { build } from "esbuild";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { NOTICES, collectNotices, licenseFile, renderNotices, writeNotices } from "../plugins/notices.js";
import { tempDir } from "./helpers.js";

const client = fileURLToPath(new URL("../", import.meta.url));

/** A package in pnpm's layout: node_modules/.pnpm/<name>@<version>/node_modules/<name>/. */
function fakePackage(root: string, name: string, files: Record<string, string>): string {
  const dir = join(root, "node_modules/.pnpm", `${name.replace("/", "+")}@1.0.0`, "node_modules", name);
  mkdirSync(join(dir, "lib"), { recursive: true });
  for (const [file, content] of Object.entries(files)) writeFileSync(join(dir, file), content);
  writeFileSync(join(dir, "lib/index.js"), "export {};\n");
  return join(dir, "lib/index.js");
}

describe("third-party notices (TEMPA-110)", () => {
  it("picks the plain licence file first, in any spelling", () => {
    expect(licenseFile(["README.md", "LICENSE-MIT", "LICENSE.md", "LICENSE"])).toBe("LICENSE");
    expect(licenseFile(["package.json", "license.txt"])).toBe("license.txt");
    expect(licenseFile(["LICENCE"])).toBe("LICENCE");
    expect(licenseFile(["COPYING"])).toBe("COPYING");
    expect(licenseFile(["README.md", "licenses.json"])).toBeUndefined();
  });

  it("lists each package once, sorted, with its licence text verbatim in a fence it cannot close", () => {
    const text = renderNotices([
      { name: "zod", version: "4.0.0", license: "MIT", licenseText: "MIT text\r\n" },
      {
        name: "@scope/a",
        version: "1.0.0",
        license: "Apache-2.0",
        licenseText: "has ``` inside",
        noticeText: "N",
      },
      { name: "zod", version: "4.0.0", license: "MIT", licenseText: "MIT text\r\n" },
    ]);
    expect(text).toContain("| @scope/a | 1.0.0 | Apache-2.0 |\n| zod | 4.0.0 | MIT |\n");
    expect(text.match(/^## /gm)).toHaveLength(2);
    expect(text.indexOf("## @scope/a 1.0.0")).toBeLessThan(text.indexOf("## zod 4.0.0"));
    expect(text).toContain("````text\nhas ``` inside\n````");
    expect(text).toContain("NOTICE:\n\n```text\nN\n```");
    expect(text).toContain("```text\nMIT text\n```");
    expect(text).toMatch(/not covered by Tempa's EUPL-1\.2 \(`LICENSE`\)/);
  });

  it("reads name, version, licence, licence file and NOTICE of every package the inputs come from", () => {
    const root = tempDir();
    const a = fakePackage(root, "@scope/a", {
      "package.json": JSON.stringify({ name: "@scope/a", version: "1.0.0", license: "Apache-2.0" }),
      LICENSE: "Apache text",
      NOTICE: "Apache notice",
    });
    const b = fakePackage(root, "b", {
      "package.json": JSON.stringify({ name: "b", version: "2.0.0", license: "MIT" }),
      "LICENSE.md": "MIT text",
    });
    expect(collectNotices([a, b, join(root, "src/main.ts")])).toEqual([
      {
        name: "@scope/a",
        version: "1.0.0",
        license: "Apache-2.0",
        licenseText: "Apache text",
        noticeText: "Apache notice",
      },
      { name: "b", version: "2.0.0", license: "MIT", licenseText: "MIT text" },
    ]);
  });

  it("refuses a bundled package without a licence or a licence file: its notice would be missing", () => {
    const root = tempDir();
    const noFile = fakePackage(root, "nofile", {
      "package.json": JSON.stringify({ name: "nofile", version: "1.0.0", license: "MIT" }),
    });
    expect(() => collectNotices([noFile])).toThrow("nofile@1.0.0 has no licence file");
    const noLicense = fakePackage(root, "nolicense", {
      "package.json": JSON.stringify({ name: "nolicense", version: "1.0.0" }),
      LICENSE: "text",
    });
    expect(() => collectNotices([noLicense])).toThrow("nolicense@1.0.0 has no licence in package.json");
    expect(() => writeNotices([join(root, "src/main.ts")], join(root, NOTICES))).toThrow(
      "found no bundled npm packages",
    );
  });

  it(
    "covers every npm package in the real bundle and the embedded WebAssembly",
    { timeout: 30_000 },
    async () => {
      const result = await build({
        entryPoints: [join(client, "src/main.ts")],
        bundle: true,
        write: false,
        outfile: join(tempDir(), "tempa.js"),
        platform: "node",
        target: "node20",
        format: "esm",
        define: { __TEMPA_VERSION__: '"0.0.0"' },
        metafile: true,
        absWorkingDir: client,
        logLevel: "silent",
      });
      // As client/embed-wasm.mjs embeds them.
      const require = createRequire(join(client, "package.json"));
      const wasm = ["tree-sitter-bash/tree-sitter-bash.wasm", "web-tree-sitter/web-tree-sitter.wasm"];
      const inputs = [
        ...Object.keys(result.metafile.inputs).map((p) => resolve(client, p)),
        ...wasm.map((m) => require.resolve(m)),
      ];
      const out = join(tempDir(), NOTICES);
      expect(writeNotices(inputs, out)).toBeGreaterThan(5);
      const text = readFileSync(out, "utf8");
      for (const name of [
        "@modelcontextprotocol/sdk",
        "@open-policy-agent/opa-wasm",
        "zod",
        "tree-sitter-bash",
        "web-tree-sitter",
      ])
        expect(text, name).toMatch(new RegExp(`^## ${name.replace("/", "\\/")} \\d`, "m"));
      const embedder = readFileSync(join(client, "embed-wasm.mjs"), "utf8");
      for (const module of wasm) expect(embedder).toContain(`"${module}"`);
    },
  );
});
