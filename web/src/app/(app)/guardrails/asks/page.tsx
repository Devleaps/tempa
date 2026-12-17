import type { Metadata } from "next";
import { TelemetryError } from "@/components/telemetry-error";
import { AsksView } from "@/components/asks-view";
import { CardLoading, Deferred } from "@/components/deferred";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { SubNav } from "@/components/sub-nav";
import { PageHeader } from "@/components/ui";
import { dashboardPeriod } from "@/lib/dashboard";
import { dayRange } from "@/lib/format";
import { decisionsNode, focusNode, guardrailsAccess, guardrailsTabs } from "@/lib/guardrails";
import { ASKS_HREF, onTenant } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Asks" };

/**
 * The asks report (#679): the tool calls Tempa asked developers about in the last 30 days, per rule and command shape,
 * with how they answered and what to turn into an allow or a deny. The report reads the telemetry store and streams
 * into its own part (#674); the header and tabs show at once.
 */
export default async function AsksPage({
  searchParams,
}: {
  searchParams: Promise<{ node?: string | string[]; from?: string; to?: string }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  const access = guardrailsAccess(me.roles);
  if (!access.decisions) return <NoAccess section="Asks" roles={rolesWith("kpi.read")} />;
  const sp = await searchParams;
  const focus = focusNode(sp.node);
  const period = dashboardPeriod({ from: sp.from, to: sp.to }, new Date());
  const node = decisionsNode(me.roles, me.tenant, focus);
  const report = load((api) => api.asksReport({ node, ...dayRange(period.from, period.to) }));
  return (
    <>
      <PageHeader
        eyebrow="Guardrails"
        title="Asks"
        description={`The tool calls Tempa asked your developers to confirm, ${period.from} to ${period.to}, the most first: how they answered, and which to turn into an allow or a deny. Draft this change makes a config draft; nothing is published without the normal approval.`}
      />
      <SubNav label="Guardrails" links={guardrailsTabs(access)} current={ASKS_HREF} />
      <Deferred promise={report} fallback={<CardLoading what="the asks" />}>
        {(result) =>
          "error" in result ? (
            <TelemetryError error={result.error} reads="the asks report" what="the asks" />
          ) : (
            <QueryProvider>
              <AsksView
                report={result.data}
                canDraft={onTenant(me.roles, "config.edit")}
                canSeeRequests={access.exceptions}
              />
            </QueryProvider>
          )
        }
      </Deferred>
    </>
  );
}
