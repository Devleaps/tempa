import { describe, expect, it } from "vitest";
import type { PolicyBundleSummary, SampleResult } from "./api-types";
import {
  bundleUsedBy,
  decisionText,
  lineCount,
  lineMarkers,
  policyFileKind,
  sampleFromCommand,
  sampleName,
  sampleToSave,
  sortedBundles,
  validBundleName,
  validPolicyFile,
} from "./policies";

describe("names", () => {
  it("takes a bundle name that is a Rego package and not a keyword or a test package", () => {
    expect(validBundleName("python_uv")).toBe(true);
    for (const bad of ["my-rules", "Rules", "1st", "import", "rules_test", "", "x".repeat(65)])
      expect(validBundleName(bad), bad).toBe(false);
  });

  it("takes .rego files and samples.yaml in the bundle's folder", () => {
    expect(validPolicyFile("git.rego")).toBe(true);
    expect(validPolicyFile("sub/git_test.rego")).toBe(true);
    expect(validPolicyFile("samples.yaml")).toBe(true);
    for (const bad of ["../x.rego", "notes.md", ".hidden.rego", "a b.rego"])
      expect(validPolicyFile(bad), bad).toBe(false);
    expect([policyFileKind("a.rego"), policyFileKind("a_test.rego"), policyFileKind("samples.yaml")]).toEqual(
      ["rule", "test", "samples"],
    );
  });
});

describe("bundles", () => {
  it("says who uses a bundle, bundles: as add", () => {
    expect(
      bundleUsedBy([
        { node: "acme", list: "bundles" },
        { node: "team-data", list: "remove" },
      ]),
    ).toBe("acme adds it, team-data removes it");
    expect(bundleUsedBy([])).toBeNull();
  });

  it("lists the config's own bundles before the packs'", () => {
    const base = { folder: "", files: [], rules: 1, tests: 0, samples: null, used_by: [], issues: [] };
    const bundles: PolicyBundleSummary[] = [
      { ...base, name: "py_uv", pack: "py", read_only: true },
      { ...base, name: "zeta", pack: null, read_only: false },
      { ...base, name: "alpha", pack: null, read_only: false },
    ];
    expect(sortedBundles(bundles).map((b) => b.name)).toEqual(["alpha", "zeta", "py_uv"]);
  });
});

describe("line markers", () => {
  it("puts each issue of the file on its line, the worst level winning", () => {
    const markers = lineMarkers(
      [
        { file: "policies/x/a.rego", line: 3, message: "build", level: "warning" },
        { file: "policies/x/a.rego", line: 3, message: "parse", level: "error" },
        { file: "policies/x/a.rego", line: null, message: "no package", level: "error" },
        { file: "policies/x/b.rego", line: 3, message: "other file", level: "error" },
      ],
      "policies/x/a.rego",
    );
    expect(markers.get(3)).toEqual({ level: "error", messages: ["build", "parse"] });
    expect(markers.get(1)).toEqual({ level: "error", messages: ["no package"] });
    expect(markers.size).toBe(2);
  });

  it("counts lines as the editor shows them", () => {
    expect(lineCount("")).toBe(1);
    expect(lineCount("a\nb\n")).toBe(2);
    expect(lineCount("a\nb")).toBe(2);
  });
});

describe("samples", () => {
  it("names a sample after its command, uniquely", () => {
    expect(sampleName("  git   push  ", [])).toBe("git push");
    expect(sampleName("git push", ["git push", "git push (2)"])).toBe("git push (3)");
    expect(sampleFromCommand("pip install x", [], "deny")).toEqual({
      name: "pip install x",
      command: "pip install x",
      expect: "deny",
    });
    expect(sampleFromCommand("ls", [])).toEqual({ name: "ls", command: "ls" });
  });

  it("keeps a tried sample with the draft's decision as its expectation", () => {
    const result = {
      sample: { name: "pip", command: "pip install x" },
      draft: { decision: "deny", reason: "Use uv", guidance: null, policy_ids: ["py"] },
    } as unknown as SampleResult;
    expect(sampleToSave(result)).toEqual({ name: "pip", command: "pip install x", expect: "deny" });
    const failed = { ...result, draft: { error: "no node" } } as unknown as SampleResult;
    expect(sampleToSave(failed)).toEqual({ name: "pip", command: "pip install x" });
  });

  it("shows a decision in a line", () => {
    expect(
      decisionText({
        decision: "deny",
        reason: "Use uv",
        policy_ids: ["py_uv"],
      } as unknown as Parameters<typeof decisionText>[0]),
    ).toBe("deny: Use uv (py_uv)");
    expect(decisionText({ error: "no node 'x'" })).toBe("no node 'x'");
    expect(decisionText(null)).toBe("not live");
  });
});
