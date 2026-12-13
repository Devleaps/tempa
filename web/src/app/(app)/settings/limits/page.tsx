import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { RetentionSetting } from "@/components/retention-setting";
import { SubNav } from "@/components/sub-nav";
import { LimitSettingsTable } from "@/components/tenant-settings-table";
import { Card, PageHeader } from "@/components/ui";
import { LIMITS_HREF, settingsTabs } from "@/lib/config-pages";
import { moduleLinks } from "@/lib/module-slots";
import { tenantOwner } from "@/lib/nav";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Limits and retention" };

/**
 * The tenant's telemetry retention and its features and limits, for platform owners of the whole tenant: the
 * first Settings page, unless a module brings Settings pages of its own (its `settingsLinks` slot), which then
 * show the same.
 */
export default async function LimitsPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!tenantOwner(me.roles)) {
    return <NoAccess section="Limits and retention" roles="platform owners of the whole organisation" />;
  }
  const settings = await load((api) => api.tenantSettings());
  return (
    <>
      <PageHeader
        eyebrow="Settings"
        title="Limits and retention"
        description="How long Tempa keeps your organisation's telemetry, and the limits set for it."
      />
      <SubNav label="Settings" links={settingsTabs(moduleLinks("settingsLinks", me))} current={LIMITS_HREF} />
      {"error" in settings ? (
        <ApiErrorState error={settings.error} what="the tenant settings" />
      ) : (
        <>
          {settings.data.retention ? (
            <Card
              id="retention"
              title="Telemetry retention"
              description="How long Tempa keeps your organisation's telemetry"
              className="mb-4"
            >
              <QueryProvider>
                <RetentionSetting initial={settings.data} />
              </QueryProvider>
            </Card>
          ) : null}
          <Card
            id="limits"
            title="Features and limits"
            description="Read-only; where each value comes from: the tenant, the environment (home tenant) or the default"
          >
            <LimitSettingsTable settings={settings.data} />
          </Card>
        </>
      )}
    </>
  );
}
