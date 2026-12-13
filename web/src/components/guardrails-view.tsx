import Link from "next/link";
import type { ApiError } from "@/lib/api";
import type { ExceptionRequestInbox, PolicyDecisionRow } from "@/lib/api-types";
import { COVERAGE_INFO } from "@/lib/coverage";
import type { Period } from "@/lib/dashboard";
import { formatDate, formatDateTime, formatNumber } from "@/lib/format";
import {
  EXCEPTIONS_SHOWN,
  GUARDRAIL_CAPABILITIES,
  KILL_KIND_LABELS,
  bundleSource,
  depth,
  failModeSummary,
  failsOpen,
  hookFailure,
  openRequestsOn,
  type GuardrailNode,
  type Guardrails,
  type GuardrailsAccess,
} from "@/lib/guardrails";
import { decisionsByPolicy, decisionsPresent } from "@/lib/kpi";
import { CHANGES_HREF, EXCEPTIONS_HREF, GUARDRAILS_HREF, INSIGHTS_HREF, TEAMS_HREF } from "@/lib/nav";
import { VIA_LABELS, VIA_TONES, switchEffect, switchTarget } from "@/lib/rollout";
import { modeInfo, shortSha } from "@/lib/why";
import { ApiErrorState } from "./api-error";
import { DecisionLegend, StackedBars } from "./charts";
import { CardLoading, Deferred } from "./deferred";
import { TelemetryError } from "./telemetry-error";
import { Badge, Card, EmptyState, Mono, TableFrame, td, th } from "./ui";

/** The tree's depth as an indent (static classes, so Tailwind sees them). */
const INDENT = ["", "pl-4", "pl-8", "pl-12", "pl-16"] as const;
const link = "text-fg underline underline-offset-2";

/** Decisions per policy over a period: the KPI's rows, its error, or null when the viewer may not read it. */
export type GuardrailDecisions = { rows: PolicyDecisionRow[]; period: Period } | { error: ApiError } | null;

function Harnesses({ data }: { data: Guardrails }) {
  const summary = failModeSummary(data.nodes);
  const open = failsOpen(data.harnesses);
  const closed = data.nodes.some((n) => n.fail_mode.value === "closed");
  return (
    <Card
      id="coverage"
      title="Fail mode and coverage per harness"
      description="How each coding harness carries a deny, an ask and a locked bundle, from its capability matrix, and what it does when the hook does not answer."
      className="mb-4"
    >
      {summary ? <p className="mb-3 text-sm">{summary}</p> : null}
      <TableFrame label="Coverage per harness">
        <thead>
          <tr>
            <th className={th} scope="col">
              Harness
            </th>
            {GUARDRAIL_CAPABILITIES.map((c) => (
              <th key={c.id} className={th} scope="col">
                {c.label}
              </th>
            ))}
            <th className={th} scope="col">
              Hook does not answer
            </th>
          </tr>
        </thead>
        <tbody>
          {data.harnesses.map((h) => (
            <tr key={h.id}>
              <th className={`${td} text-left font-medium`} scope="row">
                {h.name}
                {h.support === "planned" ? (
                  <span className="block text-xs text-fg-subtle">planned</span>
                ) : null}
              </th>
              {GUARDRAIL_CAPABILITIES.map((c) => {
                const cell = h.capabilities[c.id];
                if (!cell) return <td key={c.id} className={td} />;
                return (
                  <td key={c.id} className={td}>
                    <Badge
                      tone={COVERAGE_INFO[cell.level].tone}
                      title={[cell.how, cell.rule_summary].filter(Boolean).join(". ")}
                    >
                      {cell.level === "degraded" && cell.rule ? `degraded: ${cell.rule}` : cell.level}
                    </Badge>
                  </td>
                );
              })}
              <td className={`${td} text-xs text-fg-muted`}>{hookFailure(h)}</td>
            </tr>
          ))}
        </tbody>
      </TableFrame>
      {closed && open.length ? (
        <p className="mt-3 text-sm text-fg-muted">
          A closed fail mode does not hold in {open.map((h) => h.name).join(", ")}: when the hook process
          itself does not answer, the harness runs the call.
        </p>
      ) : null}
    </Card>
  );
}

function Bundles({ node }: { node: GuardrailNode }) {
  if (!node.policies.length) return <span className="text-fg-muted">none</span>;
  return (
    <ul className="flex flex-col gap-1">
      {node.policies.map((b) => (
        <li key={b.name} className="flex flex-wrap items-center gap-1.5">
          <Mono className="text-fg">{b.name}</Mono>
          <Badge tone={b.mode === "locked" ? "strong" : "neutral"} title={modeInfo(b.mode).description}>
            {modeInfo(b.mode).label.toLowerCase()}
          </Badge>
          <span className="text-xs text-fg-subtle">{bundleSource(b, node.path)}</span>
        </li>
      ))}
    </ul>
  );
}

function Nodes({ data }: { data: Guardrails }) {
  return (
    <Card
      id="policies"
      title="Policies per node"
      description="The policy bundles each node's developers get, with their lock and where they come from. A locked bundle cannot be removed below the level that set it."
      className="mb-4"
      actions={data.live ? <Mono>{shortSha(data.live.ref)}</Mono> : undefined}
    >
      {data.nodes.length ? (
        <TableFrame label="Policies per node">
          <thead>
            <tr>
              <th className={th}>Node</th>
              <th className={th}>Policy bundles</th>
              <th className={th}>No policy matches</th>
              <th className={th}>Fail mode</th>
              <th className={th}>Exceptions</th>
              <th className={th}>Served</th>
            </tr>
          </thead>
          <tbody>
            {data.nodes.map((n) => (
              <tr key={n.node}>
                <td className={td}>
                  <span className={`inline-block ${INDENT[Math.min(depth(n), INDENT.length - 1)]}`}>
                    <Link href={`${TEAMS_HREF}/${encodeURIComponent(n.node)}`} className={link}>
                      {n.name}
                    </Link>{" "}
                    <span className="text-xs text-fg-subtle">{n.kind}</span>
                  </span>
                </td>
                <td className={td}>
                  <Bundles node={n} />
                </td>
                <td className={td}>
                  <Badge>{n.default_decision}</Badge>
                </td>
                <td className={td}>
                  <Badge tone={n.fail_mode.value === "closed" ? "ok" : "neutral"}>{n.fail_mode.value}</Badge>
                </td>
                <td className={`${td} tempa-num`}>{formatNumber(n.exceptions)}</td>
                <td className={td}>
                  <Badge tone={VIA_TONES[n.via]}>{VIA_LABELS[n.via]}</Badge>
                </td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
      ) : (
        <EmptyState title="No config is live yet">
          Each node&apos;s policy bundles show here once a config version is published.
        </EmptyState>
      )}
    </Card>
  );
}

function Decisions({ decisions }: { decisions: GuardrailDecisions }) {
  if (decisions === null) {
    return (
      <p className="text-sm text-fg-muted">
        Decision counts are for roles that read the KPIs. Your roles do not include them.
      </p>
    );
  }
  if ("error" in decisions) {
    return (
      <TelemetryError error={decisions.error} reads="the decision counts" what="the decisions per policy" />
    );
  }
  if (!decisions.rows.length) return <EmptyState title="No policy decisions in this period" />;
  const policies = decisionsByPolicy(decisions.rows);
  return (
    <>
      <p className="mb-3 text-xs text-fg-muted">
        {formatDate(decisions.period.from)} to {formatDate(decisions.period.to)}
      </p>
      <div className="mb-3">
        <DecisionLegend decisions={decisionsPresent(decisions.rows)} />
      </div>
      <StackedBars
        title="Decisions per policy"
        rows={policies.map((p) => ({
          label: p.policy,
          total: p.total,
          parts: p.byDecision.map((d) => ({ key: d.decision, value: d.count })),
        }))}
      />
      <div className="mt-4">
        <TableFrame label="Decisions per policy">
          <thead>
            <tr>
              <th className={th}>Policy</th>
              <th className={th}>Decisions</th>
            </tr>
          </thead>
          <tbody>
            {policies.map((p) => (
              <tr key={p.policy}>
                <td className={td}>
                  <Mono>{p.policy}</Mono>
                </td>
                <td className={`${td} text-xs text-fg-muted`}>
                  {p.byDecision.map((d) => `${formatNumber(d.count)} ${d.decision}`).join(" · ")}
                </td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
      </div>
    </>
  );
}

function KillSwitches({ data, access }: { data: Guardrails; access: GuardrailsAccess }) {
  return (
    <Card
      id="kill"
      title="Kill switches and withdrawn assets"
      description="A kill switch serves a node the last known good version or the minimal profile. The kill list withdraws an asset from every profile."
      className="mb-4"
      actions={
        access.killSwitch ? (
          <Link href={`${CHANGES_HREF}/rollout`} className={`${link} text-sm`}>
            Rollout and safety
          </Link>
        ) : undefined
      }
    >
      <h3 className="mb-2 text-sm font-semibold">Kill switches engaged</h3>
      {data.kill_switches.length ? (
        <ul className="mb-4 flex flex-col gap-2 text-sm">
          {data.kill_switches.map((s) => (
            <li key={s.id}>
              <Badge tone="err">{s.mode === "minimal" ? "minimal" : "last good"}</Badge> on {switchTarget(s)}:{" "}
              {switchEffect(s)}.
              <span className="block text-xs text-fg-muted">
                {s.reason} · {s.created_by} · {formatDateTime(s.created_at)}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mb-4 text-sm text-fg-muted">No kill switch covers your part of the tree.</p>
      )}
      <h3 className="mb-2 text-sm font-semibold">Withdrawn assets (kill list)</h3>
      {data.kill_list.length ? (
        <TableFrame label="Kill list">
          <thead>
            <tr>
              <th className={th}>Asset</th>
              <th className={th}>Reason</th>
              <th className={th}>Since</th>
            </tr>
          </thead>
          <tbody>
            {data.kill_list.map((e) => (
              <tr key={`${e.kind}/${e.name}`}>
                <td className={td}>
                  <Mono>{e.name}</Mono>{" "}
                  <span className="text-xs text-fg-subtle">{KILL_KIND_LABELS[e.kind] ?? e.kind}</span>
                </td>
                <td className={`${td} text-sm`}>{e.reason}</td>
                <td className={`${td} text-xs text-fg-muted`}>{formatDate(e.at)}</td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
      ) : (
        <p className="text-sm text-fg-muted">Nothing is withdrawn.</p>
      )}
    </Card>
  );
}

function Exceptions({
  inbox,
  nodes,
}: {
  inbox: ExceptionRequestInbox | { error: ApiError };
  nodes: GuardrailNode[];
}) {
  if ("error" in inbox) return <ApiErrorState error={inbox.error} what="the exception requests" />;
  const waiting = openRequestsOn(inbox, nodes);
  const open = waiting.slice(0, EXCEPTIONS_SHOWN);
  return (
    <>
      <p className="mb-3 text-sm">
        {waiting.length === 0
          ? "No exception request waits for you here."
          : `${formatNumber(waiting.length)} open exception ${waiting.length === 1 ? "request waits" : "requests wait"} for you here.`}{" "}
        <Link href={EXCEPTIONS_HREF} className={link}>
          Exception requests
        </Link>
      </p>
      {open.length ? (
        <ul className="flex flex-col gap-1 text-sm">
          {open.map((r) => (
            <li key={r.id}>
              <Mono>{r.decision.policy_ids.join(", ") || r.decision.tool}</Mono>{" "}
              <span className="text-fg-muted">
                on {r.decision.node} · {formatDate(r.created_at)}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

/**
 * The Guardrails page (gap audit 5.4 step 7): what guards tool calls in the viewer's part of the tree, in one
 * read. Changing a guardrail stays in a config draft (Changes); the page links there instead of editing.
 */
export function GuardrailsView({
  data,
  access,
  decisions,
  exceptions,
  focus,
}: {
  data: Guardrails;
  access: GuardrailsAccess;
  /** As a promise, the card streams in when the decisions arrive and the rest of the page does not wait. */
  decisions: GuardrailDecisions | Promise<GuardrailDecisions>;
  /** The open requests for an approver; null for anyone else. */
  exceptions: ExceptionRequestInbox | { error: ApiError } | null;
  /** The page's `?node=`: the view is that node's subtree. */
  focus?: string;
}) {
  return (
    <>
      {focus ? (
        <p className="mb-4 text-sm">
          For <Mono>{focus}</Mono> and the nodes below it.{" "}
          <Link href={GUARDRAILS_HREF} className={link}>
            Show your whole part of the tree
          </Link>
        </p>
      ) : null}
      <Harnesses data={data} />
      <Nodes data={data} />
      <Card
        id="decisions"
        title="Decisions per policy"
        description="How often each Tempa policy allowed, asked or denied a tool call in your part of the tree."
        className="mb-4"
        actions={
          access.decisions ? (
            <Link
              href={`${INSIGHTS_HREF}${focus ? `?${new URLSearchParams({ node: focus })}` : ""}#kpi-policy-decisions`}
              className={`${link} text-sm`}
            >
              Per team in Insights
            </Link>
          ) : undefined
        }
      >
        {decisions instanceof Promise ? (
          <Deferred promise={decisions} fallback={<CardLoading what="the decisions per policy" />}>
            {(settled) => <Decisions decisions={settled} />}
          </Deferred>
        ) : (
          <Decisions decisions={decisions} />
        )}
      </Card>
      <KillSwitches data={data} access={access} />
      {exceptions ? (
        <Card id="exceptions" title="Exception requests" className="mb-4">
          <Exceptions inbox={exceptions} nodes={data.nodes} />
        </Card>
      ) : null}
      <p className="text-sm text-fg-muted">
        {access.edit ? (
          <>
            To change a policy, a lock or the fail mode, make a draft in{" "}
            <Link href={`${CHANGES_HREF}/drafts`} className={link}>
              Changes
            </Link>
            : it goes through the normal approval and publish.
          </>
        ) : (
          "This page is read-only. Policies, locks and the fail mode change through a config draft, which platform owners and standards owners make."
        )}
      </p>
    </>
  );
}
