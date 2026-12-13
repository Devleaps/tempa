import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { IncidentConsole } from "@/components/incident-console";
import { NotOperator, OperatorNav } from "@/components/operator-nav";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Incidents · Operator console" };

/** The status page's incidents (TEMPA-131), for the installation's operators. */
export default async function OperatorIncidentsPage() {
  const me = await getViewer();
  if (!me) return null;
  const header = (
    <PageHeader
      eyebrow="Operator console"
      title="Incidents"
      description={
        <>
          What customers see on the public <Link href="/status">status page</Link>. Follow
          docs/operations/incidents.md: severity, roles, and the customer e-mail, which Tempa drafts and a
          person sends.
        </>
      }
    />
  );
  if (!me.operator) {
    return (
      <>
        {header}
        <NotOperator reason={me.operator_refused} />
      </>
    );
  }
  const list = await load((api) => api.operatorIncidents());
  return (
    <>
      {header}
      <OperatorNav installation={me} current="/operator/incidents" />
      {"error" in list ? (
        <ApiErrorState error={list.error} what="the incidents" />
      ) : (
        <QueryProvider>
          <IncidentConsole initial={list.data} />
        </QueryProvider>
      )}
    </>
  );
}
