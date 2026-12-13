import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { CardLoading, Deferred } from "@/components/deferred";
import { GuardrailsView, type GuardrailDecisions } from "@/components/guardrails-view";
import { NoAccess } from "@/components/no-access";
import { SubNav } from "@/components/sub-nav";
import { PageHeader } from "@/components/ui";
import type { KpiQuery } from "@/lib/api-types";
import { type Period, dashboardPeriod } from "@/lib/dashboard";
import { dayRange } from "@/lib/format";
import { decisionsNode, focusNode, guardrailsAccess, guardrailsTabs } from "@/lib/guardrails";
import { GUARDRAILS_HREF } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Guardrails" };

async function policyDecisions(q: KpiQuery, period: Period): Promise<GuardrailDecisions> {
  const result = await load((api) => api.kpi("policy_decisions", q));
  return "error" in result ? result : { rows: result.data.rows, period };
}

/**
 * What guards tool calls (gap audit 5.4 step 7): policies per node with lock and source, the fail mode and how
 * each harness carries it, decisions per policy over the last 30 days, kill switches, the kill list and the
 * open exception requests. tempa-api scopes every part to the viewer's nodes; editing stays in Changes.
 */
export default async function GuardrailsPage({
  searchParams,
}: {
  searchParams: Promise<{ node?: string | string[] }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  const access = guardrailsAccess(me.roles);
  if (!access.read) return <NoAccess section="Guardrails" roles={rolesWith("config.read")} />;
  // `?node=` (the team hub links there): that node's subtree; the API answers 403 outside the viewer's scope.
  const focus = focusNode((await searchParams).node);
  const period = dashboardPeriod({}, new Date());
  const node = decisionsNode(me.roles, me.tenant, focus);
  // The decisions per policy read the telemetry store (ClickHouse) and stream into their own card (#674); the
  // header shows at once, and the guardrails themselves (Postgres) do not wait for the decisions. The focus,
  // else the node Insights opens on; the API counts only the teams in the viewer's own scope.
  const query = { node, ...dayRange(period.from, period.to) };
  const decisions = access.decisions ? policyDecisions(query, period) : null;
  const guardrails = Promise.all([
    load((api) => api.guardrails(focus)),
    access.exceptions ? load((api) => api.exceptionRequests("open")) : null,
  ]);
  return (
    <>
      <PageHeader
        eyebrow="What agents get"
        title="Guardrails"
        description="What guards your developers' tool calls, per node: the policies in force, the fail mode, kill switches and withdrawn assets. Read-only; changes go through a config draft."
      />
      <SubNav label="Guardrails" links={guardrailsTabs(access)} current={GUARDRAILS_HREF} />
      <Deferred promise={guardrails} fallback={<CardLoading what="the guardrails" />}>
        {([data, exceptions]) =>
          "error" in data ? (
            <ApiErrorState error={data.error} what="the guardrails" />
          ) : (
            <GuardrailsView
              data={data.data}
              access={access}
              decisions={decisions ?? null}
              exceptions={exceptions === null ? null : "error" in exceptions ? exceptions : exceptions.data}
              focus={focus}
            />
          )
        }
      </Deferred>
    </>
  );
}
