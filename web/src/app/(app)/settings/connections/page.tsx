import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { ApiErrorState } from "@/components/api-error";
import { ConnectionsView } from "@/components/connections-view";
import { QueryProvider } from "@/components/query-provider";
import { SubNav } from "@/components/sub-nav";
import { PageHeader } from "@/components/ui";
import { settingsTabs } from "@/lib/config-pages";
import { moduleLinks } from "@/lib/module-slots";
import { MY_CONNECTIONS_HREF, TENANT_CONNECTIONS_HREF, tenantOwner } from "@/lib/nav";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Connected apps" };

/**
 * Every member's MCP connections in this organisation, with who each acts as and Disconnect: for platform
 * owners of the whole tenant. Anyone else lands on their own connected apps (this was that page before, so old
 * links and bookmarks keep working).
 */
export default async function TenantConnectionsPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!tenantOwner(me.roles)) redirect(MY_CONNECTIONS_HREF);
  const connections = await load((api) => api.tenantMcpConnections());
  return (
    <>
      <PageHeader
        eyebrow="Settings"
        title="Connected apps"
        description="Every AI app that uses Tempa in this organisation through Tempa's MCP server, and the person it acts as. Disconnect one that should no longer have access: it must sign in again."
      />
      <SubNav
        label="Settings"
        links={settingsTabs(moduleLinks("settingsLinks", me))}
        current={TENANT_CONNECTIONS_HREF}
      />
      {"error" in connections ? (
        <ApiErrorState error={connections.error} what="the organisation's connected apps" />
      ) : (
        <QueryProvider>
          <ConnectionsView initial={connections.data} scope="tenant" />
        </QueryProvider>
      )}
      <p className="mt-4 text-sm text-fg-muted">
        Your own connections are also under{" "}
        <Link href={MY_CONNECTIONS_HREF} className="text-fg underline underline-offset-2 hover:text-accent">
          Me, Connected apps
        </Link>
        . Connections made with a pasted token (a device login) are not listed: revoke that device in the
        Fleet.
      </p>
    </>
  );
}
