import type { ReactNode } from "react";
import { renderToReadableStream, renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import type { ExceptionRequestInbox, RoleBinding, Role } from "@/lib/api-types";
import { guardrailsAccess, type Guardrails, type GuardrailHarness } from "@/lib/guardrails";
import { GuardrailsView, type GuardrailDecisions } from "./guardrails-view";

/** The Guardrails page (gap audit 5.4 step 7) per role, and its empty states. */

function bind(role: Role, path: string): RoleBinding {
  return { role, path, node: path.split(".").pop()! };
}

const OWNER = [bind("platform_owner", "devleaps")];
const NODE_ADMIN = [bind("node_admin", "devleaps.opco-nl")];
const LEAD = [bind("team_lead", "devleaps.opco-nl.dept-delivery.team-platform")];
const AUDITOR = [bind("auditor", "devleaps")];
const PLATFORM = "devleaps.opco-nl.dept-delivery.team-platform";
const PERIOD = { from: "2026-10-17", to: "2026-11-15" };

function harness(id: string, name: string, fail_mode: GuardrailHarness["fail_mode"]): GuardrailHarness {
  const enforced = {
    level: "enforced" as const,
    capability: "deny",
    rule: null,
    how: "hook",
    rule_summary: null,
  };
  return {
    id,
    name,
    support: "supported",
    fail_mode,
    capabilities: {
      deny: enforced,
      ask: { ...enforced, capability: "ask", level: "degraded", rule: "ask-as-deny", rule_summary: "denies" },
      lock_down: { ...enforced, capability: "lock_down", level: "advisory" },
    },
  };
}

const HARNESSES = [harness("claude-code", "Claude Code", "closed"), harness("codex", "Codex", "open")];

const DATA: Guardrails = {
  live: { id: "v1", ref: "fixture1", source: "github", status: "live" },
  nodes: [
    {
      node: "team-platform",
      name: "Platform",
      kind: "team",
      path: PLATFORM,
      via: "live",
      version: "fixture1",
      policies: [
        { name: "universal", set_at: "devleaps", mode: "locked", pack: null },
        { name: "python_uv", set_at: PLATFORM, mode: "locked", pack: "python-basics" },
      ],
      default_decision: "ask",
      fail_mode: { value: "closed", set_at: "devleaps", mode: "locked" },
      exceptions: 1,
    },
  ],
  kill_switches: [
    {
      id: "s1",
      node: "team-platform",
      mode: "minimal",
      fallback: null,
      reason: "bad release",
      created_by: "owner@example.com",
      created_at: "2026-11-14T10:00:00Z",
      released_at: null,
      released_by: null,
    },
  ],
  kill_list: [
    {
      kind: "bundle",
      name: "old_rules",
      reason: "too strict",
      by: "owner@example.com",
      at: "2026-11-10T09:00:00Z",
    },
  ],
  harnesses: HARNESSES,
};

const EMPTY: Guardrails = { live: null, nodes: [], kill_switches: [], kill_list: [], harnesses: HARNESSES };

const DECISIONS: GuardrailDecisions = {
  rows: [
    { team: "team-platform", policy: "universal", decision: "deny", decisions: 4 },
    { team: "team-platform", policy: "universal", decision: "allow", decisions: 40 },
  ],
  period: PERIOD,
};

const INBOX: ExceptionRequestInbox = {
  open: 1,
  requests: [
    {
      id: "r1",
      status: "open",
      requester: "dev@example.com",
      decision: {
        id: "d1",
        at: "2026-11-14T10:00:00Z",
        tool: "Bash",
        decision: "deny",
        policy_ids: ["universal.git_push_force"],
        node: "team-platform",
        team: "team-platform",
        harness: "claude-code",
      },
      reason: "release branch",
      command: null,
      decided_by: null,
      decline_reason: null,
      draft: null,
      created_at: "2026-11-14T10:05:00Z",
      closed_at: null,
    },
  ],
};

function render(
  roles: RoleBinding[],
  data: Guardrails = DATA,
  decisions: GuardrailDecisions | undefined = undefined,
): string {
  const access = guardrailsAccess(roles);
  return renderToStaticMarkup(
    <GuardrailsView
      data={data}
      access={access}
      decisions={decisions === undefined ? (access.decisions ? DECISIONS : null) : decisions}
      exceptions={access.exceptions ? INBOX : null}
    />,
  );
}

function text(html: string): string {
  return html
    .replace(/<[^>]+>/g, " ")
    .replace(/&#x27;/g, "'")
    .replace(/\s+/g, " ");
}

describe("the Guardrails page per role", () => {
  it("shows a platform owner every part, with links to Changes and Rollout and safety", () => {
    const html = render(OWNER);
    const page = text(html);
    expect(page).toContain("universal");
    expect(page).toContain("from devleaps");
    expect(page).toContain("pack python-basics, set here");
    expect(page).toContain("Fail mode closed, locked at devleaps.");
    expect(page).toContain("A closed fail mode does not hold in Codex");
    expect(page).toContain("degraded: ask-as-deny");
    expect(page).toContain("bad release");
    expect(page).toContain("old_rules");
    expect(page).toContain("1 open exception request waits for you here.");
    expect(html).toContain('href="/guardrails/exceptions"');
    expect(html).toContain('href="/config/drafts"');
    expect(html).toContain('href="/config/rollout"');
    expect(html).toContain('href="/insights#kpi-policy-decisions"');
    expect(html).toContain('href="/teams/team-platform"');
    expect(page).toContain("40 allow · 4 deny");
  });

  it("gives a node admin the kill switch link and the requests, but no draft link", () => {
    const html = render(NODE_ADMIN);
    expect(html).toContain('href="/config/rollout"');
    expect(html).toContain('href="/guardrails/exceptions"');
    expect(html).not.toContain('href="/config/drafts"');
    expect(text(html)).toContain("This page is read-only.");
  });

  it("gives a team lead their nodes, decisions and requests, without kill switch or draft links", () => {
    const html = render(LEAD);
    expect(html).toContain('href="/guardrails/exceptions"');
    expect(html).not.toContain('href="/config/rollout"');
    expect(html).not.toContain('href="/config/drafts"');
    expect(text(html)).toContain("40 allow · 4 deny");
  });

  it("keeps an auditor read-only: no requests, no kill switch, no draft", () => {
    const html = render(AUDITOR);
    const page = text(html);
    expect(page).toContain("universal");
    expect(page).toContain("40 allow · 4 deny");
    expect(html).not.toContain('href="/guardrails/exceptions"');
    expect(html).not.toContain('href="/config/rollout"');
    expect(html).not.toContain('href="/config/drafts"');
    expect(page).not.toContain("dev@example.com");
    expect(page).toContain("This page is read-only.");
  });

  it("says when the viewer's roles do not include the decision counts", () => {
    expect(text(render(OWNER, DATA, null))).toContain("Your roles do not include them.");
  });
});

describe("the Guardrails page for one node (?node=, from the team hub)", () => {
  it("says which subtree it shows, links back to the whole tree and keeps Insights on the node", () => {
    const access = guardrailsAccess(OWNER);
    const html = renderToStaticMarkup(
      <GuardrailsView
        data={DATA}
        access={access}
        decisions={DECISIONS}
        exceptions={INBOX}
        focus="team-platform"
      />,
    );
    expect(text(html)).toContain("For team-platform and the nodes below it.");
    expect(html).toContain('href="/guardrails"');
    expect(html).toContain('href="/insights?node=team-platform#kpi-policy-decisions"');
  });

  it("counts only the requests on the nodes it shows", () => {
    const elsewhere = { ...DATA, nodes: DATA.nodes.map((n) => ({ ...n, node: "team-data" })) };
    const page = text(
      renderToStaticMarkup(
        <GuardrailsView
          data={elsewhere}
          access={guardrailsAccess(OWNER)}
          decisions={DECISIONS}
          exceptions={INBOX}
          focus="team-data"
        />,
      ),
    );
    expect(page).toContain("No exception request waits for you here.");
    expect(page).not.toContain("universal.git_push_force");
  });
});

describe("the Guardrails page when there is nothing", () => {
  it("says no config is live, nothing is switched off or withdrawn, and no request waits", () => {
    const access = guardrailsAccess(OWNER);
    const page = text(
      renderToStaticMarkup(
        <GuardrailsView
          data={EMPTY}
          access={access}
          decisions={{ rows: [], period: PERIOD }}
          exceptions={{ open: 0, requests: [] }}
        />,
      ),
    );
    expect(page).toContain("No config is live yet");
    expect(page).toContain("No policy decisions in this period");
    expect(page).toContain("No kill switch covers your part of the tree.");
    expect(page).toContain("Nothing is withdrawn.");
    expect(page).toContain("No exception request waits for you here.");
    // The harness matrix does not depend on the config.
    expect(page).toContain("Claude Code");
  });

  it("says the telemetry store is not there instead of an error", () => {
    const error = new ApiError("kpi", 503, "ClickHouse is not configured");
    expect(text(render(OWNER, DATA, { error }))).toContain("No telemetry yet");
  });

  it("says where telemetry goes when the installation keeps none (TEMPA-330)", () => {
    const error = new ApiError(
      "kpi",
      409,
      "telemetry is sent to your own OTEL product: this installation keeps no telemetry in Tempa",
    );
    expect(error.telemetryElsewhere).toBe(true);
    const page = text(render(OWNER, DATA, { error }));
    expect(page).toContain("Telemetry goes to your own OTEL product");
    expect(page).not.toContain("No telemetry yet");
    expect(new ApiError("kpi", 409, "a draft is open").telemetryElsewhere).toBe(false);
  });
});

/** What the server has streamed after `ms`: the shell and every part that settled by then. */
async function streamed(node: ReactNode, ms = 200): Promise<string> {
  const stream = await renderToReadableStream(node);
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  const deadline = Date.now() + ms;
  let html = "";
  while (Date.now() < deadline) {
    const left = deadline - Date.now();
    const next = await Promise.race([
      reader.read(),
      new Promise<null>((resolve) => setTimeout(() => resolve(null), left)),
    ]);
    if (next === null || next.done) break;
    html += decoder.decode(next.value);
  }
  void reader.cancel();
  return html;
}

describe("the decisions per policy stream into their card (#674)", () => {
  it("shows every other part while the decisions are still loading", async () => {
    const access = guardrailsAccess(OWNER);
    const never = new Promise<GuardrailDecisions>(() => undefined);
    const html = text(
      await streamed(<GuardrailsView data={DATA} access={access} decisions={never} exceptions={INBOX} />),
    );
    expect(html).toContain("Loading the decisions per policy");
    expect(html).toContain("Policies per node");
    expect(html).toContain("Kill switches and withdrawn assets");
    expect(html).toContain("Exception requests");
  });

  it("fills the card in when they arrive, and shows their error there", async () => {
    const access = guardrailsAccess(OWNER);
    const decisions = Promise.resolve(DECISIONS);
    const arrived = await streamed(
      <GuardrailsView data={DATA} access={access} decisions={decisions} exceptions={INBOX} />,
    );
    expect(text(arrived)).toContain("40 allow");
    const error = new ApiError("kpi", 503, "ClickHouse is not configured");
    const failing = Promise.resolve({ error });
    const failed = text(
      await streamed(<GuardrailsView data={DATA} access={access} decisions={failing} exceptions={INBOX} />),
    );
    expect(failed).toContain("No telemetry yet");
    expect(failed).toContain("Policies per node");
  });
});
