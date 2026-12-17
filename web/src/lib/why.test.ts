import { describe, expect, it } from "vitest";
import type { Profile, Why } from "@/generated";
import type { EffectiveSources, ItemChain, RuleSources } from "./api-types";
import {
  describeStep,
  describeWhy,
  formatSettingValue,
  isInherited,
  modeCounts,
  modeInfo,
  nodeIdOf,
  pathChain,
  profileSections,
  ruleSource,
  shortSha,
} from "./why";

const why = (node: string, mode: Why["mode"], version = "3f2c1a9d0e4b5a6c7d8e9f00"): Why => ({
  node,
  mode,
  version,
});

const profile: Profile = {
  version: "fixture1",
  issued_at: "2026-10-17T00:00:00Z",
  expires_at: "2026-10-24T00:00:00Z",
  tenant: { id: "devleaps", name: "Devleaps" },
  node: { id: "team-platform", path: "devleaps.opco-nl.dept-delivery.team-platform", kind: "team" },
  standards: [
    { name: "git-and-pr", content: "# Git", content_hash: "h1", why: why("devleaps", "extendable") },
    {
      name: "python-fastapi",
      content: "# FastAPI",
      content_hash: "h2",
      why: why("devleaps.opco-nl.dept-delivery.team-platform", "extendable"),
    },
  ],
  skills: [],
  commands: [
    {
      name: "review",
      content: "Review",
      content_hash: "h3",
      why: why("devleaps.opco-nl.dept-delivery.team-platform", "open"),
    },
  ],
  agents: [],
  policies: { bundles: [{ name: "universal", why: why("devleaps", "locked") }], default_decision: "ask" },
  mcp: [{ name: "company-docs", url: "https://mcp.example", why: why("devleaps", "extendable") }],
  permissions: { allow: [], ask: ["Bash(git push:*)"], deny: ["Bash(terraform apply:*)"] },
  settings: {
    telemetry: { value: true, why: why("devleaps", "locked") },
    sync_interval: { value: "15m", why: why("devleaps.opco-nl.dept-delivery.team-platform", "open") },
  },
  telemetry: { enabled: true, log_prompts: false, log_tool_details: false },
  offline: { allow_tools: ["Read"], default_decision: "ask" },
};

const sources: EffectiveSources = {
  standards: { "git-and-pr": "standards/git-and-pr.md" },
  skills: {},
  commands: { review: "commands/review.md" },
  agents: {},
  mcp: { "company-docs": "mcp/company-docs.yaml" },
  policies: { universal: "policies/universal" },
  nodes: {},
};

describe("why helpers", () => {
  it("labels every mode and explains it", () => {
    expect(modeInfo("locked").label).toBe("Locked");
    expect(modeInfo("extendable").description).toMatch(/add to it/);
    expect(modeInfo("open").description).toMatch(/override/);
    expect(modeInfo("weird").label).toBe("weird");
  });

  it("reads node ids and chains from dotted paths", () => {
    expect(nodeIdOf("devleaps.opco-nl")).toBe("opco-nl");
    expect(nodeIdOf("devleaps")).toBe("devleaps");
    expect(pathChain("devleaps.opco-nl.team-a")).toEqual([
      { id: "devleaps", path: "devleaps" },
      { id: "opco-nl", path: "devleaps.opco-nl" },
      { id: "team-a", path: "devleaps.opco-nl.team-a" },
    ]);
  });

  it("shortens git shas only", () => {
    expect(shortSha("3f2c1a9d0e4b5a6c7d8e9f00")).toBe("3f2c1a9");
    expect(shortSha("fixture1")).toBe("fixture1");
    expect(shortSha("96cd7f5d7f2db924e55c9dabc0a98cab3ed551e7+9498adbb2712")).toBe("96cd7f5+9498adb");
    expect(shortSha(null)).toBe("—");
  });

  it("describes and places the why", () => {
    const w = why("devleaps.opco-nl", "locked");
    expect(describeWhy(w)).toBe("Set at devleaps.opco-nl (locked) in config version 3f2c1a9");
    expect(isInherited(w, "devleaps.opco-nl.team-a")).toBe(true);
    expect(isInherited(w, "devleaps.opco-nl")).toBe(false);
  });

  it("formats setting values", () => {
    expect(formatSettingValue(true)).toBe("on");
    expect(formatSettingValue(false)).toBe("off");
    expect(formatSettingValue("15m")).toBe("15m");
    expect(formatSettingValue(null)).toBe("—");
    expect(formatSettingValue({ a: 1 })).toBe('{"a":1}');
  });
});

describe("profileSections", () => {
  const sections = profileSections(profile, sources);

  it("groups the profile in a fixed order", () => {
    expect(sections.map((s) => s.key)).toEqual([
      "standards",
      "skills",
      "commands",
      "agents",
      "policies",
      "mcp",
      "permissions",
      "settings",
    ]);
  });

  it("keeps each item's why and source file", () => {
    const standards = sections.find((s) => s.key === "standards")!;
    expect(standards.items.map((i) => [i.name, i.why.node, i.source])).toEqual([
      ["git-and-pr", "devleaps", "standards/git-and-pr.md"],
      ["python-fastapi", "devleaps.opco-nl.dept-delivery.team-platform", undefined],
    ]);
    expect(standards.items[0]!.asset?.content).toBe("# Git");
    expect(sections.find((s) => s.key === "policies")!.items[0]!.source).toBe("policies/universal");
    expect(sections.find((s) => s.key === "policies")!.note).toMatch(/ask/);
    expect(sections.find((s) => s.key === "mcp")!.items[0]!.mcp?.url).toBe("https://mcp.example");
  });

  it("lists permissions as rules and settings sorted by name", () => {
    expect(sections.find((s) => s.key === "permissions")!.rules?.deny).toEqual(["Bash(terraform apply:*)"]);
    expect(sections.find((s) => s.key === "settings")!.items.map((i) => i.name)).toEqual([
      "sync_interval",
      "telemetry",
    ]);
  });

  it("works without sources", () => {
    expect(profileSections(profile).find((s) => s.key === "commands")!.items[0]!.source).toBeUndefined();
  });

  it("counts items per mode", () => {
    expect(modeCounts(sections)).toEqual({ locked: 2, extendable: 3, open: 2 });
  });
});

describe("the chain per item (TEMPA-273)", () => {
  const TEAM = "devleaps.opco-nl.dept-delivery.team-platform";
  const chains: Record<string, Record<string, ItemChain>> = {
    standards: {
      "git-and-pr": { present: true, steps: [{ node: "devleaps", action: "added", mode: "extendable" }] },
    },
    skills: {
      "tdd-workflow": {
        present: false,
        steps: [
          { node: "devleaps", action: "added", mode: "open" },
          { node: TEAM, action: "removed", mode: "extendable" },
        ],
      },
    },
  };
  const ruleSources: RuleSources = {
    allow: {},
    ask: { "Bash(git push:*)": TEAM },
    deny: { "Bash(terraform apply:*)": "devleaps" },
  };
  const traced = profileSections(profile, sources, { chains, ruleSources });

  it("puts the chain on each item and lists items removed on the path with both steps", () => {
    const standards = traced.find((s) => s.key === "standards")!;
    expect(standards.items[0]!.chain?.steps).toEqual([
      { node: "devleaps", action: "added", mode: "extendable" },
    ]);
    expect(standards.items[1]!.chain).toBeUndefined();
    const skills = traced.find((s) => s.key === "skills")!;
    expect(skills.items).toEqual([]);
    expect(skills.removed.map((r) => [r.name, r.chain.steps.map(describeStep)])).toEqual([
      ["tdd-workflow", ["Added at devleaps (open)", `Removed at ${TEAM} (extendable)`]],
    ]);
  });

  it("names the node that set every permission rule", () => {
    const permissions = traced.find((s) => s.key === "permissions")!;
    expect(ruleSource(permissions.ruleSources, "deny", "Bash(terraform apply:*)")).toBe("devleaps");
    expect(ruleSource(permissions.ruleSources, "ask", "Bash(git push:*)")).toBe(TEAM);
    expect(ruleSource(undefined, "allow", "Read")).toBeNull();
  });

  it("works without a trace", () => {
    const plain = profileSections(profile, sources);
    expect(plain.every((s) => s.removed.length === 0 && s.ruleSources === undefined)).toBe(true);
  });
});
