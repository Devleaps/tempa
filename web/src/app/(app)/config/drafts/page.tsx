import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { ConfigPageTop } from "@/components/config-page";
import { DraftsList } from "@/components/drafts-view";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { StatusLegend } from "@/components/sub-nav";
import { Card } from "@/components/ui";
import { DRAFT_LEGEND, configViewer } from "@/lib/config-pages";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Config drafts" };

/** The tenant's config drafts (TEMPA-084): changes that are not live yet, and their approvals (TEMPA-088). */
export default async function DraftsPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="Config drafts" roles={rolesWith("config.read")} />;
  }
  const drafts = await load((api) => api.drafts());
  const viewer = configViewer(me.roles, "data" in drafts ? drafts.data.mode : null);
  return (
    <>
      <ConfigPageTop page="drafts" title="Drafts and approvals" viewer={viewer} />
      <Card
        id="edit"
        title="Drafts"
        description={
          viewer.canEdit
            ? "Most recently changed first. Start a draft from the live version, or upload the whole config as a .zip or .tar.gz"
            : "Most recently changed first"
        }
      >
        {"error" in drafts ? (
          <ApiErrorState error={drafts.error} what="the drafts" />
        ) : (
          <>
            {drafts.data.live === null ? (
              <p className="mb-3 text-sm text-fg-muted">
                No configuration is published yet.{" "}
                {viewer.canEdit
                  ? "Start the tenant's first config here: add your teams in its Tree tab, then publish it."
                  : "Platform owners publish the tenant's first config here."}
              </p>
            ) : null}
            <QueryProvider>
              <DraftsList initial={drafts.data} canEdit={viewer.canEdit} canStart={viewer.canEditContent} />
            </QueryProvider>
            <StatusLegend label="Draft statuses" entries={DRAFT_LEGEND} />
          </>
        )}
      </Card>
    </>
  );
}
