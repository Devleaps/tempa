import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { PlanHint } from "@/components/decision-trail-plan";
import { TrailTable } from "@/components/decision-trail";
import { NoAccess } from "@/components/no-access";
import { SessionTable } from "@/components/session-trail";
import { CommitSearch, FoundCommits } from "@/components/trail-commits";
import { Card, PageHeader } from "@/components/ui";
import { needsPlan } from "@/lib/decision-trail";
import { tenantOwner, trailReader } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { commitQuery } from "@/lib/trail-commits";

export const metadata: Metadata = { title: "Decision trails" };
export const dynamic = "force-dynamic";

/** Who may read them (#678): auditors and platform owners bound on the tenant node itself. */
const TRAIL_READERS = `${rolesWith("decision_trail.read")} of the whole tenant`;

export default async function DecisionTrailsPage({
  searchParams,
}: {
  searchParams: Promise<{ commit?: string | string[] }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  if (!trailReader(me.roles)) {
    return <NoAccess section="The decision trails" roles={TRAIL_READERS} />;
  }
  const { commit } = await searchParams;
  const typed = (Array.isArray(commit) ? commit[0] : commit)?.trim() || undefined;
  const sha = commitQuery(typed);
  const [result, sessions, found] = await Promise.all([
    load((api) => api.decisionTrails({ limit: 100 })),
    load((api) => api.sessionTrails({ limit: 100 })),
    sha ? load((api) => api.commitTrail(sha)) : undefined,
  ]);
  return (
    <>
      <PageHeader
        eyebrow="Evidence"
        title="Decision trails"
        description="The agent's complete history of every session, and per pull request it created: the prompts, its answers, every tool call with its output, and Tempa's decisions. Secrets are redacted; every read is in the audit log."
      />
      {"error" in result ? null : (
        <Card
          className="mb-4"
          title="From a commit"
          description="Which agent sessions made a commit, and in which pull request"
        >
          <div className="flex flex-col gap-4">
            <CommitSearch value={typed} invalid={typed !== undefined && !sha} />
            {!found ? null : "error" in found ? (
              <ApiErrorState error={found.error} what="the commit" />
            ) : (
              <FoundCommits commits={found.data.commits} />
            )}
          </div>
        </Card>
      )}
      {"error" in result ? (
        result.error.status === 403 && needsPlan(result.error.detail) ? (
          <PlanHint detail={result.error.detail} owner={tenantOwner(me.roles)} />
        ) : (
          <ApiErrorState error={result.error} what="the decision trails" />
        )
      ) : (
        <Card
          className="mb-4"
          title="Pull requests"
          description={`${result.data.total} in all, newest first · kept ${result.data.retention_days} days after the last push`}
        >
          <TrailTable trails={result.data.trails} />
        </Card>
      )}
      {"error" in sessions ? (
        "error" in result ? null : (
          <ApiErrorState error={sessions.error} what="the sessions" />
        )
      ) : (
        <Card
          title="Sessions"
          description={`${sessions.data.total} in all, newest first · kept ${sessions.data.unlinked_retention_days} days after the last turn, or ${sessions.data.retention_days} when the session has a pull request or a commit`}
        >
          <SessionTable sessions={sessions.data.sessions} />
        </Card>
      )}
    </>
  );
}
