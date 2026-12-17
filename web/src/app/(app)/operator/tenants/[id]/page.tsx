import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { NotOperator, OperatorNav } from "@/components/operator-nav";
import { OperatorTenantView } from "@/components/operator-tenant";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { slotComponents } from "@/lib/module-slots";
import { oidcConfig } from "@/lib/oidc";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Tenant · Operator console" };

/**
 * One tenant for operators (TEMPA-057): facts, lifecycle, operator settings and the support view, with the cards
 * modules add (their `operatorTenant` slot).
 */
export default async function OperatorTenantPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const me = await getViewer();
  if (!me) return null;
  if (!me.operator) {
    return (
      <>
        <PageHeader eyebrow="Operator console" title={id} />
        <NotOperator reason={me.operator_refused} />
      </>
    );
  }
  const tenant = await load((api) => api.operatorTenant(id));
  const entra = oidcConfig();
  // Only what a consent link needs (TEMPA-061); the client secret never leaves the server.
  const consent = entra
    ? { clientId: entra.clientId, redirectUri: entra.redirectUri, multiTenant: entra.multiTenant }
    : null;
  return (
    <>
      <PageHeader
        eyebrow="Operator console"
        title={"data" in tenant ? tenant.data.name : id}
        description={
          <>
            Tenant <span className="font-mono">{id}</span> ·{" "}
            <Link href="/operator" className="underline-offset-2 hover:underline">
              all tenants
            </Link>
          </>
        }
      />
      <OperatorNav installation={me} current={null} />
      {"error" in tenant ? (
        <ApiErrorState error={tenant.error} what={`tenant ${id}`} />
      ) : (
        <QueryProvider>
          <OperatorTenantView initial={tenant.data} consent={consent}>
            {slotComponents("operatorTenant").map((Slot, i) => (
              <Slot key={i} me={me} tenant={tenant.data} />
            ))}
          </OperatorTenantView>
        </QueryProvider>
      )}
    </>
  );
}
