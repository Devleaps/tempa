// The shared rendering building blocks (TEMPA-126): standards-within-size-cap and commands-as-skills.
import { describe, expect, it } from "vitest";

import type { Asset } from "../src/generated/index.js";
import { commandAsSkill, commandsAsSkills } from "../src/render/commands-as-skills.js";
import { renderMarkdown, splitFrontmatter } from "../src/render/markdown.js";
import { header } from "../src/render/plan.js";
import { orderStandards, standardsWithinSizeCap } from "../src/render/standards-cap.js";

const why = { node: "devleaps", mode: "extendable" as const, version: "v1" };
const locked = { ...why, mode: "locked" as const };

function asset(name: string, content: string, extra: Partial<Asset> = {}): Asset {
  return { name, content, content_hash: `sha256:${name}`, why, ...extra };
}

const fullTextPath = (s: Asset) => `.codex/tempa/standards/${s.name}.md`;
const bytes = (t: string) => Buffer.byteLength(t, "utf8");

describe("standards-within-size-cap", () => {
  const python = asset("python", "# Python\n\nUse uv.\n", { description: "How we write Python" });
  const security = asset("security", "---\npaths: src/**\n---\n# Security\n\nNo secrets in code.\n", {
    why: locked,
  });
  const big = asset("big", `# Big\n\n${"x".repeat(2000)}\n`);

  it("puts locked standards first", () => {
    expect(orderStandards([python, big, security]).map((s) => s.name)).toEqual(["security", "python", "big"]);
  });

  it("keeps everything in full when it fits", () => {
    const packed = standardsWithinSizeCap([python, security], { capBytes: 32 * 1024, fullTextPath });
    expect(packed.full).toEqual(["security", "python"]);
    expect(packed.summarised).toEqual([]);
    expect(packed.fits).toBe(true);
    expect(packed.content).toBe(
      "## security (locked)\n\n# Security\n\nNo secrets in code.\n\n## python\n\n# Python\n\nUse uv.\n",
    );
  });

  it("summarises the rest with a pointer once a standard no longer fits", () => {
    const packed = standardsWithinSizeCap([python, big, security], {
      capBytes: 600,
      fullTextPath,
      preamble: "# Tempa standards",
    });
    expect(packed.full).toEqual(["security", "python"]);
    expect(packed.summarised).toEqual(["big"]);
    expect(packed.fits).toBe(true);
    expect(packed.bytes).toBe(bytes(packed.content));
    expect(packed.bytes).toBeLessThanOrEqual(600);
    expect(packed.content.startsWith("# Tempa standards\n\n## security (locked)")).toBe(true);
    expect(packed.content).toContain("- `big`: Big Full text: `.codex/tempa/standards/big.md`");
    expect(packed.content).not.toContain("xxx");
  });

  it("keeps the priority order: once one is summarised, so is everything after it", () => {
    const small = asset("small", "Tiny.");
    const packed = standardsWithinSizeCap([big, small], { capBytes: 500, fullTextPath });
    expect(packed.full).toEqual([]);
    expect(packed.summarised).toEqual(["big", "small"]);
  });

  it("summarises a locked standard too big for the cap rather than cutting it", () => {
    const hugeLocked = asset("rules", `# Rules\n\n${"y".repeat(5000)}\n`, { why: locked });
    const packed = standardsWithinSizeCap([hugeLocked, python], { capBytes: 1000, fullTextPath });
    expect(packed.summarised).toEqual(["rules", "python"]);
    expect(packed.content).toContain(
      "- `rules` (locked): Rules Full text: `.codex/tempa/standards/rules.md`",
    );
    expect(packed.content).not.toContain("yyy");
    expect(packed.fits).toBe(true);
  });

  it("says when even the summaries do not fit, without cutting", () => {
    const many = Array.from({ length: 20 }, (_, i) => asset(`s${i}`, `Standard ${i}.`));
    const packed = standardsWithinSizeCap(many, { capBytes: 200, fullTextPath });
    expect(packed.fits).toBe(false);
    expect(packed.summarised).toHaveLength(20);
    for (const s of many) expect(packed.content).toContain(`\`${fullTextPath(s)}\``);
  });

  it("shortens a long summary line and marks it", () => {
    const wordy = asset("wordy", "Body.", { description: "d".repeat(300) });
    const packed = standardsWithinSizeCap([big, wordy], { capBytes: 400, fullTextPath, summaryChars: 50 });
    expect(packed.content).toContain(`- \`wordy\`: ${"d".repeat(49)}… Full text:`);
  });

  it("counts bytes, not characters", () => {
    const accents = asset("accents", `# Café\n\n${"é".repeat(300)}\n`);
    const packed = standardsWithinSizeCap([accents], { capBytes: 400, fullTextPath });
    expect(packed.summarised).toEqual(["accents"]);
  });

  it("renders nothing for no standards", () => {
    expect(standardsWithinSizeCap([], { capBytes: 10, fullTextPath })).toMatchObject({
      content: "",
      bytes: 0,
      fits: true,
    });
  });
});

describe("commands-as-skills", () => {
  it("turns a command into a skill named after it, saying how to ask for it", () => {
    const review = asset(
      "review",
      "---\nallowed-tools: Bash(git diff:*)\nargument-hint: [branch]\ndescription: Review the diff\n---\nReview $ARGUMENTS against main.\n",
    );
    const { skill, dropped } = commandAsSkill(review);
    expect(dropped).toEqual(["argument-hint", "allowed-tools"]);
    const { frontmatter, body } = splitFrontmatter(skill.content);
    expect(frontmatter).toEqual([
      "name: review",
      "description: Review the diff. Use when the developer asks for the review command.",
    ]);
    expect(body).toBe(
      "Arguments: [branch]. `$ARGUMENTS` below stands for what the developer wrote after the command name; " +
        "`$1`, `$2` for its first, second word.\n\nReview $ARGUMENTS against main.\n",
    );
    expect(skill.content_hash).toBe(review.content_hash);
    expect(skill.why).toBe(review.why);
  });

  it("uses the asset description when the command has no frontmatter", () => {
    const { skill, dropped } = commandAsSkill(asset("deploy", "Deploy to dev.", { description: "Deploy" }));
    expect(dropped).toEqual([]);
    expect(skill.content).toBe(
      "---\nname: deploy\ndescription: Deploy. Use when the developer asks for the deploy command.\n---\nDeploy to dev.",
    );
  });

  it("renders like any skill afterwards (tempa- name, header)", () => {
    const { skill } = commandAsSkill(asset("deploy", "Deploy to dev."));
    const text = renderMarkdown(skill, "skill", "v1");
    expect(text.split("\n").slice(0, 4)).toEqual([
      "---",
      "name: tempa-deploy",
      "description: deploy. Use when the developer asks for the deploy command.",
      "---",
    ]);
    expect(text).toContain(header("v1", "sha256:deploy"));
  });

  it("lets a skill win a name clash and reports dropped frontmatter", () => {
    const out = commandsAsSkills(
      [asset("tdd", "Run TDD."), asset("lint", "---\nmodel: haiku\n---\nLint.")],
      [asset("tdd", "Skill.")],
    );
    expect(out.skills.map((s) => s.name)).toEqual(["lint"]);
    expect(out.skipped).toEqual([
      { asset: "tdd", reason: "a skill has the same name; command not rendered" },
      { asset: "lint", reason: "as a skill without model" },
    ]);
  });
});
