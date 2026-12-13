import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { PolicyBundleSummary, SampleResult, UnitTestRun } from "@/lib/api-types";
import { lineMarkers } from "@/lib/policies";
import { BundleList, CodeEditor, SampleTable, TraceView, UnitTestTable } from "./policy-tables";

const noop = () => undefined;
const BUNDLES: PolicyBundleSummary[] = [
  {
    name: "python_uv",
    folder: "policies/python_uv",
    pack: null,
    read_only: false,
    files: [{ file: "uv.rego", path: "policies/python_uv/uv.rego", kind: "rule", size: 10 }],
    rules: 1,
    tests: 1,
    samples: 3,
    used_by: [{ node: "team-platform", list: "bundles" }],
    issues: [
      { file: "policies/python_uv/uv.rego", line: 4, message: "x", level: "error" },
      { file: "policies/python_uv/samples.yaml", line: 2, message: "y", level: "warning" },
    ],
  },
  {
    name: "py_uv",
    folder: "packs/py/policies/py_uv",
    pack: "py",
    read_only: true,
    files: [],
    rules: 2,
    tests: 0,
    samples: null,
    used_by: [],
    issues: [],
  },
];

describe("BundleList", () => {
  it("lists bundles with their files, who uses them, packs, errors and warnings", () => {
    const html = renderToStaticMarkup(
      <BundleList bundles={BUNDLES} selected="python_uv/" onOpen={noop} onCreate={noop} />,
    );
    expect(html).toContain('aria-label="Open bundle python_uv"');
    expect(html).toContain('aria-current="true"');
    expect(html).toContain("1 rule file · 1 test file · 3 samples");
    expect(html).toContain("team-platform adds it");
    expect(html).toContain("1 errors");
    expect(html).toContain("1 warnings");
    expect(html).toContain("pack py");
    expect(html).toContain("not used by any node");
    expect(html).toContain('aria-label="New bundle"');
  });

  it("offers no New for a reader", () => {
    const html = renderToStaticMarkup(<BundleList bundles={[]} selected={null} onOpen={noop} />);
    expect(html).toContain("No policy bundles in this draft.");
    expect(html).not.toContain("New bundle");
  });
});

describe("CodeEditor", () => {
  it("numbers the lines and marks the ones with issues", () => {
    const markers = lineMarkers(
      [
        { file: "a.rego", line: 2, message: "does not compile", level: "error" },
        { file: "a.rego", line: 3, message: "opa build", level: "warning" },
      ],
      "a.rego",
    );
    const html = renderToStaticMarkup(
      <CodeEditor
        id="t"
        label="a.rego"
        value={"package a\nx if {\n}\n"}
        onChange={noop}
        readOnly
        markers={markers}
      />,
    );
    expect(html).toContain('<label for="t" class="sr-only">a.rego</label>');
    expect(html).toContain('data-marker="error"');
    expect(html).toContain('title="does not compile"');
    expect(html).toContain('data-marker="warning"');
    expect(html).toContain(">1</div>");
    expect(html).not.toContain(">4</div>");
    expect(html).toContain("readOnly");
  });
});

describe("UnitTestTable", () => {
  const run: UnitTestRun = {
    status: "failed",
    reason: null,
    opa: "1.22.0",
    files: ["policies/a/a_test.rego"],
    results: [
      {
        file: "policies/a/a_test.rego",
        line: 7,
        package: "a_test",
        name: "test_pip",
        outcome: "failed",
        message: null,
        duration_ms: 1,
      },
    ],
    issues: [],
    passed: 0,
    failed: 1,
  };

  it("shows each test with where it is and its outcome", () => {
    const html = renderToStaticMarkup(<UnitTestTable run={run} />);
    expect(html).toContain("0 passed, 1 failed · opa 1.22.0");
    expect(html).toContain("test_pip");
    expect(html).toContain("policies/a/a_test.rego:7");
  });

  it("says why tests did not run", () => {
    const skipped = renderToStaticMarkup(
      <UnitTestTable run={{ ...run, status: "skipped", reason: "no opa binary", results: [] }} />,
    );
    expect(skipped).toContain("Unit tests were not run: no opa binary");
    expect(renderToStaticMarkup(<UnitTestTable run={{ ...run, status: "none", results: [] }} />)).toContain(
      "No unit tests",
    );
  });
});

const PIP: SampleResult = {
  name: "pip",
  bundle: "python_uv",
  source: "request",
  line: null,
  label: "pip install x",
  sample: { name: "pip", command: "pip install x", expect: "deny" },
  node: "team-platform",
  draft: {
    decision: "ask",
    reason: "Prefer uv",
    guidance: null,
    policy_ids: ["python_uv"],
    bundle_version: "draft:1",
    node: "team-platform",
    bundles: ["python_uv"],
    added: null,
    trace: {
      kind: "shell",
      path: "shell_rules",
      default_decision: "ask",
      bundles: [{ name: "python_uv", decisions: [{ action: "ask", reason: "Prefer uv" }], guidances: [] }],
      segments: [
        {
          command: "pip install x",
          executable: "pip",
          decisions: [{ bundle: "python_uv", action: "ask", reason: "Prefer uv" }],
        },
      ],
    },
  },
  live: {
    decision: "deny",
    reason: "Use uv",
    guidance: null,
    policy_ids: ["python_uv"],
    bundle_version: "v1",
    node: "team-platform",
    bundles: ["python_uv"],
    added: null,
  },
  status: "failed",
  failures: ["expected deny, got ask"],
  changed: true,
};

describe("SampleTable", () => {
  it("shows expected, draft and live side by side with the failures", () => {
    const html = renderToStaticMarkup(<SampleTable results={[PIP]} onKeep={noop} />);
    expect(html).toContain("pip install x");
    expect(html).toContain("Prefer uv");
    expect(html).toContain("Use uv");
    expect(html).toContain("expected deny, got ask");
    expect(html).toContain("differs from live");
    expect(html).toContain('aria-label="Keep pip in samples.yaml"');
  });

  it("offers no Keep for samples from samples.yaml, and says when there are none", () => {
    const saved = { ...PIP, source: "policies/python_uv/samples.yaml", line: 3 };
    const html = renderToStaticMarkup(<SampleTable results={[saved]} onKeep={noop} />);
    expect(html).toContain("policies/python_uv/samples.yaml:3");
    expect(html).not.toContain("Keep pip");
    expect(renderToStaticMarkup(<SampleTable results={[]} />)).toContain("No sample events");
  });
});

describe("TraceView", () => {
  it("explains how the decision comes about", () => {
    const html = renderToStaticMarkup(<TraceView title="Draft" decision={PIP.draft} />);
    expect(html).toContain("ask: Prefer uv (python_uv)");
    expect(html).toContain("the Rego bundles on each command of the line");
    expect(html).toContain("a command no rule covers gets ask");
    expect(html).toContain("python_uv ask");
    expect(renderToStaticMarkup(<TraceView title="Live" decision={null} />)).toContain("not live");
  });
});
