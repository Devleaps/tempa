import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { ExceptionRequestsView } from "@/components/exception-requests-view";
import { QueryProvider } from "@/components/query-provider";
import { SubNav } from "@/components/sub-nav";
import { PageHeader } from "@/components/ui";
import { approvableNodes } from "@/lib/exceptions";
import { guardrailsTabs } from "@/lib/guardrails";
import { EXCEPTIONS_HREF } from "@/lib/nav";
import { hasPermission } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Exception requests" };

/**
 * The exception requests the viewer may decide (TEMPA-278): developers on nodes where the viewer approves
 * config asked for an exception from a deny. Make a draft or decline with a reason.
 */
export default async function ExceptionRequestsPage() {
  const [viewer, inbox, nodes] = await Promise.all([
    getViewer(),
    load((api) => api.exceptionRequests("open")),
    load((api) => api.nodes()),
  ]);
  const choosable = viewer && "data" in nodes ? approvableNodes(nodes.data.nodes, viewer.roles) : [];
  return (
    <>
      <PageHeader
        eyebrow="Guardrails"
        title="Exception requests"
        description="Developers on your part of the tree asked for an exception from a call Tempa denied. Turn a good request into a config draft (it then goes through the normal approval and publish), or decline it with a reason they see."
      />
      <SubNav
        label="Guardrails"
        links={guardrailsTabs({
          exceptions: true,
          decisions: viewer ? hasPermission(viewer.roles, "kpi.read") : false,
        })}
        current={EXCEPTIONS_HREF}
      />
      {"error" in inbox ? (
        <ApiErrorState error={inbox.error} what="the exception requests" />
      ) : (
        <QueryProvider>
          <ExceptionRequestsView initial={inbox.data} nodes={choosable} />
        </QueryProvider>
      )}
    </>
  );
}
