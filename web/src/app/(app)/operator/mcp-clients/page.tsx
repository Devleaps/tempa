import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { McpClientsTable } from "@/components/connection-tables";
import { NotOperator, OperatorNav } from "@/components/operator-nav";
import { PageHeader } from "@/components/ui";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "MCP clients · Operator console" };

/** The MCP clients that registered with Tempa's OAuth (TEMPA-092, TEMPA-099), for the operators. */
export default async function OperatorMcpClientsPage() {
  const me = await getViewer();
  if (!me) return null;
  const header = (
    <PageHeader
      eyebrow="Operator console"
      title="MCP clients"
      description="Clients register themselves when someone first connects them. The name is the client's own claim; the redirect URIs show where sign-ins return. Registrations nobody connected within a day are removed."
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
  const clients = await load((api) => api.mcpClients());
  return (
    <>
      {header}
      <OperatorNav installation={me} current="/operator/mcp-clients" />
      {"error" in clients ? (
        <ApiErrorState error={clients.error} what="the registered MCP clients" />
      ) : (
        <McpClientsTable clients={clients.data.clients} />
      )}
    </>
  );
}
