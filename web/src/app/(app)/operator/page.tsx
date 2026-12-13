import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { OperatorTenantsView } from "@/components/operator-console";
import { NotOperator, OperatorNav } from "@/components/operator-nav";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { slotComponents } from "@/lib/module-slots";
import { FIRST_TENANT_PAGE } from "@/lib/operator";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Operator console" };

/** The installation's tenants (TEMPA-057): operators only. A module may add cards below the list. */
export default async function OperatorPage() {
  const me = await getViewer();
  if (!me) return null;
  const header = (
    <PageHeader
      eyebrow="Operator console"
      title="Tenants"
      description="Every tenant on this installation: create, suspend, reactivate, export and delete them, set what only operators set, and open a tenant's read-only support view."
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
  const [tenants, deletions] = await Promise.all([
    load((api) => api.operatorTenants(FIRST_TENANT_PAGE)),
    load((api) => api.telemetryDeletions(true)),
  ]);
  return (
    <>
      {header}
      <OperatorNav installation={me} current="/operator" />
      {"error" in tenants ? (
        <ApiErrorState error={tenants.error} what="the tenants" />
      ) : (
        <QueryProvider>
          <OperatorTenantsView
            initial={tenants.data}
            deletions={"data" in deletions ? deletions.data : null}
          />
          {slotComponents("operatorTenants").map((Slot, i) => (
            <Slot key={i} me={me} />
          ))}
        </QueryProvider>
      )}
    </>
  );
}
