import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  type CheckResult,
  type CheckedRepo,
  type CommitOutcome,
  type GitConnection,
  type TrailCheckDetail,
  connectionFromForm,
  connectionStatus,
  declarationFromForm,
  enforcement,
  resultLabel,
} from "@/lib/trail-checks";
import { GitConnectionsView } from "./git-connections-view";
import { TrailCheckView } from "./trail-check-view";
import { CheckTable, RepoTable } from "./trail-checks";

const A = "a".repeat(40);
const B = "b".repeat(40);

const result = (more: Partial<CheckResult> = {}): CheckResult => ({
  head_sha: B,
  state: "failed",
  description: "1 of 2 commits not accounted for: bbbbbbbb",
  value: "block",
  set_by: "acme.platform",
  created_at: "2026-12-30T10:00:00Z",
  ...more,
});

const check = (outcome: CommitOutcome, more: Partial<TrailCheckDetail> = {}): TrailCheckDetail => ({
  id: "c1",
  repo: "dev.azure.com/example/web/_git/shop",
  pr_number: 7,
  pr_url: "https://dev.azure.com/example/web/_git/shop/pullrequest/7",
  base: "main",
  node: "platform",
  status: "open",
  head_sha: B,
  commit_count: 2,
  truncated: false,
  bypassed: null,
  closed_at: null,
  checked_at: "2026-12-30T10:00:00Z",
  result: result(),
  commits: [
    { sha: A, outcome: "trail", declaration: null },
    { sha: B, outcome, declaration: null },
  ],
  declarations: [],
  history: [result()],
  ...more,
});

const repo = (more: Partial<CheckedRepo> = {}): CheckedRepo => ({
  repo: "dev.azure.com/example/web/_git/shop",
  node: "platform",
  value: "block",
  set_by: "acme",
  default_branch: "main",
  required: true,
  not_enforced: false,
  ...more,
});

const connection = (more: Partial<GitConnection> = {}): GitConnection => ({
  id: "g1",
  kind: "azure_devops",
  organization: "example",
  enabled: true,
  secret_name: "pull_request_token:example",
  has_secret: true,
  failures: 0,
  last_error: null,
  last_success_at: "2026-12-30T10:00:00Z",
  updated_by: "owner@example.com",
  updated_at: "2026-12-30T10:00:00Z",
  ...more,
});

const render = (node: ReactNode) =>
  renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);

describe("a pull request's check", () => {
  it("offers to account for the commits without a trail only", () => {
    const html = render(<TrailCheckView initial={check("missing")} />);
    expect(html).toContain("1 of 2 commits not accounted for");
    expect(html.match(/type="checkbox"/g)).toHaveLength(1);
    expect(html).toContain("It cannot be changed or removed");
  });

  it("has no form when everything is accounted for, or once it is closed", () => {
    expect(render(<TrailCheckView initial={check("trail")} />)).not.toContain("<form");
    expect(render(<TrailCheckView initial={check("declared")} />)).not.toContain("<form");
    expect(render(<TrailCheckView initial={check("missing", { status: "merged" })} />)).not.toContain(
      "<form",
    );
  });

  it("shows a reason as text", () => {
    const declarations = [
      {
        id: "d1",
        kind: "no_agent" as const,
        reason: "<script>alert(1)</script>",
        commits: [B],
        created_by: "robin@example.com",
        created_at: "2026-12-30T10:00:00Z",
      },
    ];
    const html = render(<TrailCheckView initial={check("declared", { declarations })} />);
    expect(html).toContain("robin@example.com");
    expect(html).not.toContain("<script>");
  });

  it("does not show a warning as a clean pass", () => {
    const warned = result({ state: "passed", description: "Warning only. 1 of 2 commits not accounted for" });
    expect(resultLabel(warned)).toEqual({ label: "warning", tone: "warn" });
    expect(resultLabel(result({ state: "passed", description: "2 commits accounted for" })).tone).toBe("ok");
    expect(resultLabel(null).label).toBe("not checked yet");
  });

  it("says in the list that the branch policies were bypassed", () => {
    const html = render(<CheckTable checks={[check("missing", { status: "merged", bypassed: true })]} />);
    expect(html).toContain('href="/checks/c1"');
    expect(html).toContain("branch policies bypassed");
  });
});

describe("a declaration", () => {
  const form = { kind: "no_agent" as const, reason: " Fixed a typo ", commits: [A] };

  it("names commits, how they were made and why", () => {
    expect(declarationFromForm(form)).toEqual({ kind: "no_agent", reason: "Fixed a typo", commits: [A] });
    for (const wrong of [{ commits: [] }, { kind: null }, { reason: "  x " }, { reason: "x".repeat(1001) }])
      expect(declarationFromForm({ ...form, ...wrong })).toHaveProperty("error");
  });
});

describe("whether the host enforces block", () => {
  it("warns when it does not, and does not guess", () => {
    const loose = repo({ required: false, not_enforced: true });
    expect(enforcement(loose).tone).toBe("err");
    expect(render(<RepoTable repos={[loose]} />)).toContain("block is not enforced");
    expect(enforcement(repo()).label).toBe("required");
    expect(enforcement(repo({ required: null })).label).toBe("not known");
    expect(enforcement(repo({ value: "warn", required: false })).tone).toBe("neutral");
  });
});

describe("the connected organisations", () => {
  const list = (connections: GitConnection[]) => ({
    connections,
    interval_seconds: 60,
    webhook_path: "/v1/trail-checks/webhook/acme",
  });

  it("show how the last look went, worst first", () => {
    const label = (more: Partial<GitConnection>, interval = 60) =>
      connectionStatus(connection(more), interval).label;
    expect(label({})).toBe("Working");
    expect(label({ failures: 2, last_error: "no" })).toBe("Failing");
    expect(label({ has_secret: false, failures: 2 })).toBe("Token missing");
    expect(label({ enabled: false })).toBe("Paused");
    expect(label({}, 0)).toBe("Not running");
    expect(label({ last_success_at: null })).toBe("Waiting");
  });

  it("need a name and, the first time, a token", () => {
    const form = { organization: " Example ", token: "secret", enabled: true };
    const body = { kind: "azure_devops", organization: "example", enabled: true };
    expect(connectionFromForm(form, false)).toEqual({ body, token: "secret" });
    expect(connectionFromForm({ ...form, token: "" }, true)).toEqual({ body, token: null });
    expect(connectionFromForm({ ...form, token: "" }, false)).toHaveProperty("error");
    const url = { ...form, organization: "https://dev.azure.com/example" };
    expect(connectionFromForm(url, false)).toHaveProperty("error");
  });

  it("cannot be added while the secret store is off", () => {
    const off = render(<GitConnectionsView initial={list([])} storeOff />);
    expect(off).toContain("TEMPA_SECRETS_KEK");
    expect(off).not.toContain("Connect an organisation</button>");
    const on = render(<GitConnectionsView initial={list([connection()])} storeOff={false} />);
    expect(on).toContain("dev.azure.com/example");
    expect(on).toContain("Connect an organisation</button>");
  });
});
