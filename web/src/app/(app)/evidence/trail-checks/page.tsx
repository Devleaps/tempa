import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { PlanHint } from "@/components/decision-trail-plan";
import { NoAccess } from "@/components/no-access";
import { CheckTable, RepoTable } from "@/components/trail-checks";
import { Card, PageHeader } from "@/components/ui";
import { needsPlan } from "@/lib/decision-trail";
import { TRAIL_CHECK_SETTINGS_HREF, tenantOwner, trailReader } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Pull request checks" };
export const dynamic = "force-dynamic";

/** The decision trail check on pull requests (docs/trail-check.md), for the readers of the decision trails. */
export default async function TrailChecksPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!trailReader(me.roles)) {
    const roles = `${rolesWith("decision_trail.read")} of the whole tenant`;
    return <NoAccess section="The pull request checks" roles={roles} />;
  }
  const result = await load((api) => api.trailChecks({ limit: 100 }));
  const owner = tenantOwner(me.roles);
  return (
    <>
      <PageHeader
        eyebrow="Evidence"
        title="Pull request checks"
        description="Whether every commit of a pull request has a decision trail or a person's declaration, and whether the Git host waits for it."
      />
      {"error" in result ? (
        result.error.status === 403 && needsPlan(result.error.detail) ? (
          <PlanHint detail={result.error.detail} owner={owner} />
        ) : (
          <ApiErrorState error={result.error} what="the pull request checks" />
        )
      ) : (
        <>
          <Card
            className="mb-4"
            title="Repos"
            description="Where the check applies, what it does with a commit that is not accounted for, and whether a merge waits for it"
          >
            <RepoTable repos={result.data.repos} />
            {owner ? (
              <p className="mt-3 text-sm">
                <Link href={TRAIL_CHECK_SETTINGS_HREF} className="underline underline-offset-2">
                  Connect an organisation
                </Link>
              </p>
            ) : null}
          </Card>
          <Card title="Pull requests" description={`${result.data.total} in all, newest first`}>
            <CheckTable checks={result.data.checks} />
          </Card>
        </>
      )}
    </>
  );
}
