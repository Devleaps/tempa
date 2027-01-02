import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { GitConnectionsView } from "@/components/git-connections-view";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { SubNav } from "@/components/sub-nav";
import { Card, Mono, PageHeader } from "@/components/ui";
import { settingsTabs } from "@/lib/config-pages";
import { moduleLinks } from "@/lib/module-slots";
import { TRAIL_CHECK_SETTINGS_HREF, tenantOwner } from "@/lib/nav";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Pull request checks" };

/**
 * The Git hosts whose pull requests get the decision trail check (docs/trail-check.md): for platform owners of the
 * whole tenant. The MCP tools list_git_connections, set_git_connection and remove_git_connection do the same.
 */
export default async function TrailCheckSettingsPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!tenantOwner(me.roles)) {
    return <NoAccess section="Pull request checks" roles="platform owners of the whole organisation" />;
  }
  const [connections, secrets] = await Promise.all([
    load((api) => api.gitConnections()),
    load((api) => api.tenantSecrets()),
  ]);
  return (
    <>
      <PageHeader
        eyebrow="Settings"
        title="Pull request checks"
        description="Let Tempa check on every pull request that each commit has a decision trail or a declaration."
      />
      <SubNav
        label="Settings"
        links={settingsTabs(moduleLinks("settingsLinks", me))}
        current={TRAIL_CHECK_SETTINGS_HREF}
      />
      {"error" in connections ? (
        <ApiErrorState error={connections.error} what="the connected organisations" />
      ) : (
        <>
          <Card id="connections" title="Organisations" description="Azure DevOps Services">
            <QueryProvider>
              <GitConnectionsView
                initial={connections.data}
                storeOff={"data" in secrets && !secrets.data.store.enabled}
              />
            </QueryProvider>
          </Card>
          <p className="mt-4 text-sm text-fg-muted">
            The check applies to repos that a team registers and that have the decision trail on. What it does
            with a commit that is not accounted for is the setting Decision trail check of the team or a level
            above: block, warn (the default) or off. To make a merge wait for it, also require the status{" "}
            <Mono>tempa/decision-trail</Mono> in the branch policy. Tempa looks every{" "}
            {connections.data.interval_seconds} seconds; a service hook to{" "}
            <Mono>{connections.data.webhook_path}</Mono> on the Tempa API makes it sooner.
          </p>
        </>
      )}
    </>
  );
}
