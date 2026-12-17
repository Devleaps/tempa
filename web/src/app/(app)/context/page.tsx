import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { ContextView } from "@/components/context-view";
import { NoAccess } from "@/components/no-access";
import { PageHeader, secondaryButtonClass } from "@/components/ui";
import type { TenantSignInCounts } from "@/lib/api-types";
import { CONTEXT_DRAFTS_HREF } from "@/lib/context";
import { MY_SERVERS_HREF, TENANT_CONNECTIONS_HREF, tenantOwner } from "@/lib/nav";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Context" };

const link = "text-fg underline underline-offset-2 hover:text-accent";

/** Sign-in counts for platform owners of the whole tenant (the API refuses anyone else); null otherwise. */
async function signInCounts(owner: boolean): Promise<TenantSignInCounts | null> {
  if (!owner) return null;
  const result = await load((api) => api.tenantSignIns());
  return "data" in result ? result.data : null;
}

/**
 * Context (gap audit 5.4, step 8): the company context coding agents reach through MCP. Every endpoint of the
 * live config, which teams and repos get which endpoints and tools, and for platform owners how many people
 * signed in to each. Read-only: an endpoint changes in a config draft, under Changes.
 */
export default async function ContextPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="The Context page" roles={rolesWith("config.read")} />;
  }
  const owner = tenantOwner(me.roles);
  const [context, counts] = await Promise.all([load((api) => api.context()), signInCounts(owner)]);
  return (
    <>
      <PageHeader
        eyebrow="What agents get"
        title="Context"
        description="The MCP servers that give coding agents company context, such as the second brain, and which teams and repos get which tools."
        actions={
          <Link href={CONTEXT_DRAFTS_HREF} className={secondaryButtonClass}>
            Change in a draft
          </Link>
        }
      />
      {"error" in context ? (
        <ApiErrorState error={context.error} what="the MCP endpoints" />
      ) : (
        <ContextView data={context.data} counts={counts} />
      )}
      <p className="mt-4 text-sm text-fg-muted">
        Endpoints are added, changed and removed in a config draft, reviewed and published under{" "}
        <Link href={CONTEXT_DRAFTS_HREF} className={link}>
          Changes
        </Link>
        . Your own sign-ins are under{" "}
        <Link href={MY_SERVERS_HREF} className={link}>
          Me, MCP servers
        </Link>
        .
        {owner ? (
          <>
            {" "}
            The AI apps that use Tempa&apos;s own MCP server are under{" "}
            <Link href={TENANT_CONNECTIONS_HREF} className={link}>
              Settings, Connected apps
            </Link>
            .
          </>
        ) : null}
      </p>
    </>
  );
}
