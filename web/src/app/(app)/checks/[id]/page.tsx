import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { QueryProvider } from "@/components/query-provider";
import { TrailCheckView } from "@/components/trail-check-view";
import { PullRequestTitle } from "@/components/trail-checks";
import { PageHeader } from "@/components/ui";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Decision trail check" };
export const dynamic = "force-dynamic";

/**
 * The page a pull request's status links to (docs/trail-check.md): for everyone who works on the repo's node, and
 * the readers of the decision trails. tempa-api answers 404 to anyone else. No transcript shows here.
 */
export default async function TrailCheckPage({ params }: { params: Promise<{ id: string }> }) {
  const me = await getViewer();
  if (!me) return null;
  const { id } = await params;
  const check = await load((api) => api.trailCheck(id));
  return (
    <>
      <PageHeader
        eyebrow="Pull request"
        title="Decision trail check"
        description="Whether every commit can be traced back to how it was made: the recorded session of the agent, or a person's declaration."
      />
      {"error" in check ? (
        <ApiErrorState error={check.error} what="the pull request's check" />
      ) : (
        <>
          <p className="mb-4 text-sm">
            <PullRequestTitle check={check.data} />
          </p>
          <QueryProvider>
            <TrailCheckView initial={check.data} />
          </QueryProvider>
        </>
      )}
    </>
  );
}
