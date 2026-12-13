import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { ConnectionsView } from "@/components/connections-view";
import { QueryProvider } from "@/components/query-provider";
import { ExternalLink, PageHeader } from "@/components/ui";
import { MY_DEVICES_HREF } from "@/lib/nav";
import { load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Connected apps" };

// The public docs page (TEMPA-104), not the file in the private repository (TEMPA-116).
const CLIENT_DOCS = "/docs/mcp-clients";

/**
 * The MCP clients connected as the viewer (TEMPA-099): Claude Code, claude.ai, Codex, Gemini CLI, Copilot
 * after Tempa's sign-in. For everyone signed in; only their own connections, in the current tenant. Every
 * member's connections are on Settings, Connected apps, for platform owners.
 */
export default async function MyConnectionsPage() {
  const connections = await load((api) => api.mcpConnections());
  return (
    <>
      <PageHeader
        eyebrow="Me"
        title="Connected apps"
        description="The AI apps that use Tempa as you in this organisation, through Tempa's MCP server. Disconnect one you no longer use: it must sign in again."
      />
      {"error" in connections ? (
        <ApiErrorState error={connections.error} what="your connected apps" />
      ) : (
        <QueryProvider>
          <ConnectionsView initial={connections.data} />
        </QueryProvider>
      )}
      <p className="mt-4 text-sm text-fg-muted">
        How to connect an app: <ExternalLink href={CLIENT_DOCS}>MCP client setups</ExternalLink>. Connections
        made with a pasted token (a device login) are not listed here: revoke that device on{" "}
        <Link href={MY_DEVICES_HREF} className="text-fg underline underline-offset-2 hover:text-accent">
          My devices
        </Link>
        .
      </p>
    </>
  );
}
