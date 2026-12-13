import type { Metadata } from "next";
import Link from "next/link";
import { TelemetryError } from "@/components/telemetry-error";
import { ColumnChart, DecisionLegend, StackedBars } from "@/components/charts";
import { CardLoading, Deferred } from "@/components/deferred";
import { KpiTableView } from "@/components/kpi-table";
import { NoAccess } from "@/components/no-access";
import { NodePicker } from "@/components/node-picker";
import { Card, EmptyState, Mono, PageHeader, buttonClass, cn, inputClass } from "@/components/ui";
import type { ApiError } from "@/lib/api";
import type { ActiveUseRow, EnrolmentRow, KpiResult, PolicyDecisionRow } from "@/lib/api-types";
import {
  type Period,
  accountKindsTable,
  activeShare,
  activeUseTable,
  dashboardPeriod,
  dashboardPresets,
  decisionRates,
  deltaText,
  enrolmentTable,
  harnessTable,
  knownDevelopers,
  policyTable,
  previousLabel,
  previousPeriod,
  rateDelta,
  weeksIn,
} from "@/lib/dashboard";
import { dayRange, formatDate, formatNumber, formatPercent } from "@/lib/format";
import { HARNESS_ORDER, harnessCost, harnessFilter, harnessLabel, harnessTotals } from "@/lib/harness";
import {
  ACCOUNT_KIND_LABEL,
  accountKindTotals,
  activeUseByWeek,
  decisionsByPolicy,
  decisionsPresent,
  enrolmentTotals,
} from "@/lib/kpi";
import { hasPermission, nodesWith, rolesWith, scopesFor } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { nodeIdOf, shortSha } from "@/lib/why";

export const metadata: Metadata = { title: "Adoption and decisions" };

const label = "mb-1 block text-xs font-medium text-fg-muted";
/** The chart shows the largest policies; the rest are one click away (and all of them are in the table). */
const CHART_POLICIES = 12;

function KpiError({ error }: { error: ApiError }) {
  return <TelemetryError error={error} reads="this KPI" what="this KPI for that node" />;
}

/** One headline number; a rate over the period says how it moved against the previous one. */
function Stat({
  name,
  value,
  delta,
  against,
  note,
}: {
  name: string;
  value: string;
  delta?: number | null;
  against?: string;
  note?: string;
}) {
  return (
    <div>
      <p className="text-xs text-fg-muted">{name}</p>
      <p className="font-display text-2xl font-semibold tempa-num">{value}</p>
      {delta !== undefined ? (
        <p className="text-xs text-fg-muted" data-delta={delta ?? ""}>
          <span className={cn("tempa-num", delta !== null && delta !== 0 && "text-fg")}>
            {deltaText(delta)}
          </span>{" "}
          compared with {against}
        </p>
      ) : null}
      {note ? <p className="text-xs text-fg-muted">{note}</p> : null}
    </div>
  );
}

function Enrolment({
  result,
  period,
  suffix,
}: {
  result: KpiResult<"enrolment">;
  period: Period;
  suffix: string;
}) {
  const total = enrolmentTotals(result.rows);
  if (!result.rows.length) return <EmptyState title="No teams with known developers in this scope" />;
  return (
    <>
      <div className="mb-4 grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat name="Known developers" value={formatNumber(total.developers)} />
        <Stat name="Enrolled" value={formatNumber(total.enrolled)} />
        <Stat
          name="Enrolment rate"
          value={formatPercent(total.enrolment_rate)}
          note="Now: no history to compare"
        />
        <Stat
          name="On the live config"
          value={formatPercent(total.compliance_rate)}
          note="Now: no history to compare"
        />
      </div>
      <KpiTableView table={enrolmentTable(result.rows, period)} suffix={suffix} />
      <p className="mt-3 text-xs text-fg-muted">
        Enrolled: a device that is not revoked and sent a heartbeat within the stale window. On the live
        config: the enrolled device runs the live config version
        {result.live_version ? ` (${shortSha(result.live_version)})` : ""}, so it has the standards and
        policies you published last.
      </p>
    </>
  );
}

function AccountKinds({
  result,
  period,
  suffix,
}: {
  result: KpiResult<"account_kinds">;
  period: Period;
  suffix: string;
}) {
  if (!result.rows.length) return <EmptyState title="No enrolled devices in this scope" />;
  const totals = accountKindTotals(result.rows);
  return (
    <>
      <div className="mb-4 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-6">
        {totals.map((t) => (
          <Stat
            key={t.kind}
            name={ACCOUNT_KIND_LABEL[t.kind] ?? t.kind}
            value={formatNumber(t.devices)}
            note={t.attested ? `${formatNumber(t.attested)} attested training off` : undefined}
          />
        ))}
      </div>
      <KpiTableView table={accountKindsTable(result.rows, period)} suffix={suffix} />
      <p className="mt-3 text-xs text-fg-muted">
        Unknown includes Claude subscription logins Tempa cannot tell apart (personal Pro or Max, or a Team
        seat whose organisation is not pinned in the managed settings). Never which account.
      </p>
    </>
  );
}

function ActiveUse({
  result,
  previous,
  enrolment,
  periods,
  suffix,
}: {
  result: KpiResult<"active_use">;
  previous: ActiveUseRow[] | null;
  enrolment: EnrolmentRow[] | null;
  periods: { current: Period; previous: Period };
  suffix: string;
}) {
  const known = knownDevelopers(enrolment, result.rows);
  if (!result.rows.length && !previous?.length) {
    return <EmptyState title="No harness sessions in this period" />;
  }
  const now = activeShare(result.rows, known, weeksIn(periods.current));
  const before = previous ? activeShare(previous, known, weeksIn(periods.previous)) : null;
  const weeks = activeUseByWeek(result.rows);
  return (
    <>
      <div className="mb-4 grid grid-cols-2 gap-4 sm:grid-cols-3">
        <Stat name="Active per week" value={formatNumber(Math.round(now.perWeek * 10) / 10)} />
        <Stat
          name="Share of known developers"
          value={formatPercent(now.rate)}
          delta={before ? rateDelta(now.rate, before.rate) : null}
          against={previousLabel(periods.current)}
        />
        <Stat name="Known developers" value={formatNumber(now.known)} />
      </div>
      {weeks.length ? (
        <ColumnChart
          title="Active developers per week"
          unit="developers"
          points={weeks.map((w) => ({
            label: `wk ${formatDate(w.week)}`,
            value: w.active_developers,
            hint: `Week of ${formatDate(w.week)}: ${w.active_developers} active developers, ${w.sessions} sessions`,
          }))}
        />
      ) : null}
      <div className="mt-4">
        <KpiTableView table={activeUseTable(result.rows, previous, known, periods)} suffix={suffix} />
      </div>
    </>
  );
}

function PolicyDecisions({
  result,
  previous,
  periods,
  suffix,
}: {
  result: KpiResult<"policy_decisions">;
  previous: PolicyDecisionRow[] | null;
  periods: { current: Period; previous: Period };
  suffix: string;
}) {
  if (!result.rows.length) return <EmptyState title="No policy decisions in this period" />;
  const policies = decisionsByPolicy(result.rows).map((p) => ({
    label: p.policy,
    total: p.total,
    parts: p.byDecision.map((d) => ({ key: d.decision, value: d.count })),
  }));
  const now = decisionRates(result.rows);
  const before = previous ? decisionRates(previous) : null;
  const against = previousLabel(periods.current);
  return (
    <>
      <div className="mb-4 grid grid-cols-2 gap-4 sm:grid-cols-3">
        <Stat name="Decisions" value={formatNumber(now.total)} />
        <Stat
          name="Ask rate"
          value={formatPercent(now.askRate)}
          delta={before ? rateDelta(now.askRate, before.askRate) : null}
          against={against}
        />
        <Stat
          name="Deny rate"
          value={formatPercent(now.denyRate)}
          delta={before ? rateDelta(now.denyRate, before.denyRate) : null}
          against={against}
        />
      </div>
      <div className="mb-3">
        <DecisionLegend decisions={decisionsPresent(result.rows)} />
      </div>
      <StackedBars title="Decisions per policy" rows={policies.slice(0, CHART_POLICIES)} />
      {policies.length > CHART_POLICIES ? (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs text-fg-muted hover:text-fg">
            Show the other {policies.length - CHART_POLICIES} policies
          </summary>
          <div className="mt-2">
            <StackedBars title="The other policies" rows={policies.slice(CHART_POLICIES)} />
          </div>
        </details>
      ) : null}
      <div className="mt-4">
        <KpiTableView table={policyTable(result.rows, periods.current)} suffix={suffix} />
      </div>
    </>
  );
}

function HarnessUse({
  result,
  period,
  suffix,
}: {
  result: KpiResult<"harness_use">;
  period: Period;
  suffix: string;
}) {
  if (!result.rows.length) return <EmptyState title="No harness sessions in this period" />;
  const totals = harnessTotals(result.rows);
  return (
    <>
      <div className="mb-4 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {totals.map((t) => {
          const cost = harnessCost(t);
          return (
            <div key={t.harness} className="rounded-md border border-line p-3">
              <p className="text-xs text-fg-muted">{harnessLabel(t.harness)}</p>
              <p className="font-display text-2xl font-semibold tempa-num">
                {formatNumber(t.active_developers)}
                <span className="ml-1 text-xs font-normal text-fg-muted">active developers</span>
              </p>
              <p className="mt-1 text-xs text-fg-muted">
                {formatNumber(t.sessions)} sessions ·{" "}
                <span
                  title={cost.reported ? undefined : "This harness reports no cost: not free, just not known"}
                >
                  {cost.text}
                </span>
              </p>
              <p className="mt-1 text-xs text-fg-muted">
                Tempa: {formatNumber(t.decisions.allow)} allow · {formatNumber(t.decisions.ask)} ask ·{" "}
                {formatNumber(t.decisions.deny)} deny
              </p>
            </div>
          );
        })}
      </div>
      <KpiTableView table={harnessTable(result.rows, period)} suffix={suffix} />
      <p className="mt-3 text-xs text-fg-muted">
        Allow, ask and deny are Tempa&apos;s own policy decisions in that harness. Cost is in the unit the
        harness reports: US dollars for Claude Code, AI units (AIU) for GitHub Copilot. Codex and Gemini CLI
        report no cost, so it shows as not reported rather than 0.
      </p>
    </>
  );
}

export default async function DashboardPage({
  searchParams,
}: {
  searchParams: Promise<{ node?: string; from?: string; to?: string; harness?: string }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "kpi.read")) {
    return <NoAccess section="The dashboard" roles={rolesWith("kpi.read")} />;
  }
  const sp = await searchParams;
  const scopes = scopesFor(me.roles, "kpi.read");
  const defaultNode = scopes.length === 1 ? nodeIdOf(scopes[0]!) : me.tenant;
  const node = sp.node || defaultNode;
  const today = new Date();
  const period = dashboardPeriod(sp, today);
  const earlier = previousPeriod(period);
  const periods = { current: period, previous: earlier };
  const suffix = `${period.from}-${period.to}`;
  const q = { node, ...dayRange(period.from, period.to) };
  const pq = { node, ...dayRange(earlier.from, earlier.to) };
  // The harness narrows the telemetry KPIs only; the API refuses it on enrolment and account kinds (TEMPA-127).
  const harness = harnessFilter(sp.harness);
  const tq = harness ? { ...q, harness } : q;
  const ptq = harness ? { ...pq, harness } : pq;
  const onHarness = harness ? ` ${harnessLabel(harness)} only.` : "";
  const presetLinks = dashboardPresets({ node, ...period, ...(harness ? { harness } : {}) }, today);

  // Every KPI starts now and is awaited by its own card only (#674): the header, the filters and the cards
  // whose numbers are there stream at once, a slow or failing KPI holds up its card and nothing else. The
  // previous period is the same KPI over the earlier range: two more calls, no other API.
  const enrolment = load((api) => api.kpi("enrolment", q));
  const accounts = load((api) => api.kpi("account_kinds", q));
  const activeUse = load((api) => api.kpi("active_use", tq));
  const decisions = load((api) => api.kpi("policy_decisions", tq));
  const perHarness = load((api) => api.kpi("harness_use", tq));
  const activeBefore = load((api) => api.kpi("active_use", ptq));
  const decisionsBefore = load((api) => api.kpi("policy_decisions", ptq));
  // The node picker's options come from Postgres: quick, and the filters need them.
  const nodes = await load((api) => api.nodes());
  const options = "data" in nodes ? nodesWith(nodes.data.nodes, me.roles, "kpi.read") : [];

  return (
    <>
      <PageHeader
        eyebrow="Adoption and decisions"
        title="How we use AI in delivery"
        description="KPIs per team for the node you pick. Team is the lowest grain: no number here identifies a developer or a device."
      />

      <Card title="Scope and period" className="mb-4">
        <form action="/insights" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[2fr_1fr_1fr_1fr_auto]">
          <div>
            <label htmlFor="k-node" className={label}>
              Node
            </label>
            <NodePicker
              id="k-node"
              name="node"
              nodes={options}
              defaultValue={node}
              emptyOption={scopes.length !== 1 ? { label: "All of my scope", value: me.tenant } : undefined}
            />
          </div>
          <div>
            <label htmlFor="k-from" className={label}>
              From
            </label>
            <input id="k-from" name="from" type="date" defaultValue={period.from} className={inputClass} />
          </div>
          <div>
            <label htmlFor="k-to" className={label}>
              To (inclusive)
            </label>
            <input id="k-to" name="to" type="date" defaultValue={period.to} className={inputClass} />
          </div>
          <div>
            <label htmlFor="k-harness" className={label}>
              Harness
            </label>
            <select id="k-harness" name="harness" defaultValue={harness ?? ""} className={inputClass}>
              <option value="">All harnesses</option>
              {HARNESS_ORDER.map((h) => (
                <option key={h} value={h}>
                  {harnessLabel(h)}
                </option>
              ))}
            </select>
          </div>
          <div className="flex items-end">
            <button type="submit" className={buttonClass}>
              Show
            </button>
          </div>
        </form>
        <nav className="mt-3 flex flex-wrap gap-2" aria-label="Periods">
          {presetLinks.map((p) => (
            <Link
              key={p.id}
              href={p.href}
              aria-current={p.active ? "true" : undefined}
              className={cn(
                "rounded-full border px-3 py-1 text-xs",
                p.active
                  ? "border-accent bg-accent text-on-accent"
                  : "border-line-strong text-fg-muted hover:text-fg",
              )}
            >
              {p.label}
            </Link>
          ))}
        </nav>
        <p className="mt-3 text-xs text-fg-muted">
          Rates over the period are compared with {previousLabel(period)} ({formatDate(earlier.from)} to{" "}
          {formatDate(earlier.to)}).
        </p>
        <Deferred promise={enrolment} fallback={null}>
          {(result) =>
            "data" in result && result.data.scopes.length ? (
              <p className="mt-1 text-xs text-fg-muted">
                Counting: <Mono>{result.data.scopes.join(", ")}</Mono>
              </p>
            ) : null
          }
        </Deferred>
        {harness ? (
          <p className="mt-1 text-xs text-fg-muted">
            The harness narrows the telemetry KPIs. Enrolment and account kinds count devices, whatever
            harness they run.
          </p>
        ) : null}
      </Card>

      <div className="flex flex-col gap-4">
        <Card
          id="kpi-enrolment"
          title="Enrolment and live config"
          description="Who has Tempa running, and whether their device runs the config you published last. Now, not over the period."
        >
          <Deferred promise={enrolment} fallback={<CardLoading what="enrolment" />}>
            {(result) =>
              "error" in result ? (
                <KpiError error={result.error} />
              ) : (
                <Enrolment result={result.data} period={period} suffix={suffix} />
              )
            }
          </Deferred>
        </Card>
        <Card
          id="kpi-account-kinds"
          title="Claude account kinds"
          description="The kind of Claude account each enrolled device used in its last session. Now, not over the period."
        >
          <Deferred promise={accounts} fallback={<CardLoading what="account kinds" />}>
            {(result) =>
              "error" in result ? (
                <KpiError error={result.error} />
              ) : (
                <AccountKinds result={result.data} period={period} suffix={suffix} />
              )
            }
          </Deferred>
        </Card>
        <Card
          id="kpi-active-use"
          title="Active use"
          description={`How many of a team's known developers start a session in a coding harness in an average week.${onHarness}`}
        >
          <Deferred
            promise={Promise.all([activeUse, activeBefore, enrolment])}
            fallback={<CardLoading what="active use" />}
          >
            {([current, before, known]) =>
              "error" in current ? (
                <KpiError error={current.error} />
              ) : (
                <ActiveUse
                  result={current.data}
                  previous={"data" in before ? before.data.rows : null}
                  enrolment={"data" in known ? known.data.rows : null}
                  periods={periods}
                  suffix={suffix}
                />
              )
            }
          </Deferred>
        </Card>
        <Card
          id="kpi-policy-decisions"
          title="Policy decisions by policy"
          description={`How often each Tempa policy allowed, asked or denied a tool call. A count opens the work where it happened.${onHarness}`}
        >
          <Deferred
            promise={Promise.all([decisions, decisionsBefore])}
            fallback={<CardLoading what="policy decisions" />}
          >
            {([current, before]) =>
              "error" in current ? (
                <KpiError error={current.error} />
              ) : (
                <PolicyDecisions
                  result={current.data}
                  previous={"data" in before ? before.data.rows : null}
                  periods={periods}
                  suffix={suffix}
                />
              )
            }
          </Deferred>
        </Card>
        <Card
          id="kpi-harness-use"
          title="Per harness"
          description={`Adoption, Tempa's decisions and cost per coding harness, to compare them.${onHarness}`}
        >
          <Deferred promise={perHarness} fallback={<CardLoading what="use per harness" />}>
            {(result) =>
              "error" in result ? (
                <KpiError error={result.error} />
              ) : (
                <HarnessUse result={result.data} period={period} suffix={suffix} />
              )
            }
          </Deferred>
        </Card>
      </div>
    </>
  );
}
