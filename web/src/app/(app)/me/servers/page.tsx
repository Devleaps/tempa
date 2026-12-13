import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { McpServersView } from "@/components/mcp-servers-view";
import { QueryProvider } from "@/components/query-provider";
import { ExternalLink, PageHeader } from "@/components/ui";
import { ENDPOINT_NAME } from "@/lib/mcp-servers";
import { load } from "@/lib/server-api";

export const metadata: Metadata = { title: "MCP servers" };

// The public docs page (TEMPA-104): the proxy, with what a per-user MCP server needs.
const DOCS = "/docs/mcp-proxy";

function param(value: string | string[] | undefined): string | null {
  const one = Array.isArray(value) ? value[0] : value;
  return one && ENDPOINT_NAME.test(one) ? one : null;
}

/**
 * The MCP servers the viewer signs in to themselves (TEMPA-283), such as the second brain: each with its status
 * and Connect, Reconnect or Disconnect. For everyone signed in; only their own. `?connect=<endpoint>` (the link
 * the coding agent and `tempa status` show) highlights one; `?connected=` is the return from its sign-in.
 */
export default async function McpServersPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const query = await searchParams;
  const signIns = await load((api) => api.mySignIns());
  return (
    <>
      <PageHeader
        eyebrow="Me"
        title="MCP servers"
        description="Company context your coding agent reaches as you, such as the second brain. Sign in once: the agent then sees exactly what you may see there, nothing more, and nobody shares a key."
      />
      {"error" in signIns ? (
        <ApiErrorState error={signIns.error} what="your MCP servers" />
      ) : (
        <QueryProvider>
          <McpServersView
            initial={signIns.data}
            highlight={param(query.connect)}
            connected={param(query.connected)}
          />
        </QueryProvider>
      )}
      <p className="mt-4 text-sm text-fg-muted">
        Connecting opens the server&apos;s own sign-in (for Atlas: Microsoft, then &ldquo;Allow Tempa to read
        Atlas?&rdquo;). Tempa keeps the sign-in encrypted and gives your devices a short-lived token only. How
        it works: <ExternalLink href={DOCS}>Signing in to MCP servers yourself</ExternalLink>.
      </p>
    </>
  );
}
