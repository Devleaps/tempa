import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { AuditForwardingView } from "@/components/audit-forwarding-view";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { SubNav } from "@/components/sub-nav";
import { Card, PageHeader } from "@/components/ui";
import { settingsTabs } from "@/lib/config-pages";
import { moduleLinks } from "@/lib/module-slots";
import { tenantOwner } from "@/lib/nav";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Audit forwarding" };

/**
 * Where the tenant's audit log is forwarded (TEMPA-133, docs/audit.md "Forwarding"): for platform owners of
 * the whole tenant, the same rights tempa-api asks for (`tenant.settings`, and `tenant.secrets` for the
 * destination's secret). The MCP tools get_audit_forwarding, set_audit_forwarding and remove_audit_forwarding
 * do the same.
 */
export default async function AuditForwardingPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!tenantOwner(me.roles)) {
    return <NoAccess section="Audit forwarding" roles="platform owners of the whole organisation" />;
  }
  const [forwarding, secrets] = await Promise.all([
    load((api) => api.auditForwarding()),
    load((api) => api.tenantSecrets()),
  ]);
  return (
    <>
      <PageHeader
        eyebrow="Settings"
        title="Audit forwarding"
        description="Send your organisation's audit log to your SIEM as it is written, so you keep a copy in a system you control."
      />
      <SubNav
        label="Settings"
        links={settingsTabs(moduleLinks("settingsLinks", me))}
        current="/settings/audit-forwarding"
      />
      {"error" in forwarding ? (
        <ApiErrorState error={forwarding.error} what="the audit forwarding settings" />
      ) : (
        <Card
          id="forwarding"
          title="Destination"
          description="One destination per organisation; its secret is write-only and never shown again"
        >
          <QueryProvider>
            <AuditForwardingView
              initial={forwarding.data}
              secrets={"data" in secrets ? secrets.data : null}
            />
          </QueryProvider>
        </Card>
      )}
      <p className="mt-4 text-sm text-fg-muted">
        Entries go in order, at most 100 per request, until the destination answers 2xx; a failure is retried
        after 30 seconds, doubling to at most an hour. A webhook request carries a Tempa-Signature header
        (HMAC-SHA256 of the timestamp and body); every entry carries its hash, so a receiver can drop
        duplicates.
      </p>
    </>
  );
}
