import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { ConfigHomeNote } from "@/components/config-home";
import { ConfigPageTop } from "@/components/config-page";
import { ConfigSourceView } from "@/components/config-source-view";
import { GitHubAppView } from "@/components/github-app-view";
import { NoAccess } from "@/components/no-access";
import { PublishingSettings } from "@/components/publishing-settings";
import { QueryProvider } from "@/components/query-provider";
import { Card } from "@/components/ui";
import { configHome } from "@/lib/config-home";
import { configViewer } from "@/lib/config-pages";
import { configRepo } from "@/lib/env";
import { setupMessage } from "@/lib/github-app";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Source and publishing" };

/**
 * Source and publishing: where the config comes from (TEMPA-081, TEMPA-210: connect a Git repository, its
 * syncs and webhook; the source-of-truth switch, TEMPA-090; the GitHub App, TEMPA-080) and the publishing
 * settings, each editable with a confirmation (TEMPA-272). For platform owners of the whole tenant: tempa-api
 * gives the settings to no one else, so everyone else sees where the config lives and who changes it.
 */
export default async function SourcePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(await searchParams))
    if (typeof value === "string") query.set(key, value);
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="Config" roles={rolesWith("config.read")} />;
  }
  const drafts = await load((api) => api.drafts());
  const listing = "data" in drafts ? drafts.data : null;
  const viewer = configViewer(me.roles, listing?.mode ?? null);
  const [source, syncs, githubApp, tenantSettings] = viewer.owner
    ? await Promise.all([
        load((api) => api.configSource()),
        load((api) => api.configSyncs(20)),
        // The GitHub App (TEMPA-080): shown only when the installation configured it.
        load((api) => api.githubApp()),
        load((api) => api.tenantSettings()),
      ])
    : [null, null, null, null];
  const settings = tenantSettings && "data" in tenantSettings ? tenantSettings.data : null;

  return (
    <>
      <ConfigPageTop page="source" title="Source and publishing" viewer={viewer} />

      {!viewer.owner ? (
        <Card title="Where the config comes from">
          <p className="text-sm text-fg-muted">
            <ConfigHomeNote home={configHome(listing, configRepo())} canEdit={viewer.canEdit} /> Platform
            owners of the whole organisation change the source and the publishing settings.
          </p>
        </Card>
      ) : null}

      {source && syncs ? (
        <Card
          id="source"
          title="Config source"
          description="Where the config comes from: connect a Git repository, see its syncs, Sync now and set up the push webhook; or Tempa itself"
          className="mb-4"
        >
          {"error" in source ? (
            <ApiErrorState error={source.error} what="the config source" />
          ) : "error" in syncs ? (
            <ApiErrorState error={syncs.error} what="the config syncs" />
          ) : (
            <QueryProvider>
              <ConfigSourceView
                initial={source.data}
                syncs={syncs.data}
                mode={settings?.platform.config_mode ?? (source.data.source ? "git" : "managed")}
                home={settings ? settings.home : false}
                githubApp={githubApp && "data" in githubApp ? githubApp.data : null}
              />
            </QueryProvider>
          )}
          {githubApp && "data" in githubApp && githubApp.data.enabled ? (
            <div className="mt-4 border-t border-line pt-4">
              <QueryProvider>
                <GitHubAppView initial={githubApp.data} notice={setupMessage(query)} />
              </QueryProvider>
            </div>
          ) : null}
        </Card>
      ) : null}

      {tenantSettings ? (
        <Card
          id="publishing"
          title="Publishing settings"
          description="How drafts get published: approvals, pull requests from Tempa and MCP endpoint urls. Each change is confirmed and recorded in the audit log"
        >
          {"error" in tenantSettings ? (
            <ApiErrorState error={tenantSettings.error} what="the tenant settings" />
          ) : (
            <QueryProvider>
              <PublishingSettings initial={tenantSettings.data} />
            </QueryProvider>
          )}
        </Card>
      ) : null}
    </>
  );
}
