import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { TelemetryError } from "@/components/telemetry-error";
import { MyDecisionsView } from "@/components/my-decisions-view";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { load } from "@/lib/server-api";

export const metadata: Metadata = { title: "My decisions" };

/**
 * The viewer's own recent denies and asks (TEMPA-278, part of TEMPA-259), each with Ask for an exception, and
 * their exception requests with status and reason. For everyone signed in; only their own.
 */
export default async function MyDecisionsPage() {
  const [decisions, requests] = await Promise.all([
    load((api) => api.myDecisions()),
    load((api) => api.myExceptionRequests()),
  ]);
  return (
    <>
      <PageHeader
        eyebrow="Me"
        title="My decisions"
        description="Tool calls Tempa denied or asked you to confirm. When one blocks legitimate work, ask for an exception: the people who approve config for your team decide, and an agreed change goes through the normal review."
      />
      {"error" in decisions ? (
        <TelemetryError error={decisions.error} reads="your decision log" what="your decisions" />
      ) : "error" in requests ? (
        <ApiErrorState error={requests.error} what="your exception requests" />
      ) : (
        <QueryProvider>
          <MyDecisionsView initial={decisions.data} requests={requests.data.requests} />
        </QueryProvider>
      )}
    </>
  );
}
