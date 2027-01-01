import { ArrowLeft, Download } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { ApiErrorState } from "@/components/api-error";
import { PlanHint } from "@/components/decision-trail-plan";
import { PullRequestLink } from "@/components/decision-trail";
import { NoAccess } from "@/components/no-access";
import { PullRequestCommitTable, commitsSummary } from "@/components/trail-commits";
import { TimelineCard } from "@/components/trail-timeline";
import {
  Badge,
  Card,
  EmptyState,
  Mono,
  PageHeader,
  TableFrame,
  secondaryButtonClass,
  td,
  th,
} from "@/components/ui";
import { type DecisionTrailDetail, formatBytes, needsPlan } from "@/lib/decision-trail";
import { formatDateTime } from "@/lib/format";
import { DECISION_TRAILS_HREF, tenantOwner, trailReader } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { type TimelineParams, timelineQuery } from "@/lib/trail-timeline";

export const metadata: Metadata = { title: "Decision trail" };
export const dynamic = "force-dynamic";

const TRAIL_READERS = `${rolesWith("decision_trail.read")} of the whole tenant`;

function Facts({ trail }: { trail: DecisionTrailDetail }) {
  const v = trail.verification;
  const facts: [string, ReactNode][] = [
    ["Pull request", <PullRequestLink key="pr" trail={trail} />],
    ["Branch", trail.branch ? <Mono>{trail.branch}</Mono> : "—"],
    ["Work item", trail.work_item ? <Mono>{trail.work_item}</Mono> : "—"],
    ["Node", trail.node ? <Mono>{trail.node}</Mono> : "—"],
    ["Harness", trail.harness],
    ["Captured by", trail.captured_by ?? "—"],
    ["First capture", formatDateTime(trail.created_at)],
    ["Last capture", formatDateTime(trail.updated_at)],
    ["Kept until", formatDateTime(trail.retain_until)],
    [
      "Hash chain",
      v.ok ? (
        <Badge tone="ok">intact · {v.checked} segments</Badge>
      ) : (
        <Badge tone="err">
          broken at segment {v.broken_at}: {v.reason}
        </Badge>
      ),
    ],
  ];
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
      {facts.map(([term, value]) => (
        <div key={term} className="contents">
          <dt className="text-fg-muted">{term}</dt>
          <dd className="min-w-0 break-words text-fg">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Segments({ trail }: { trail: DecisionTrailDetail }) {
  return (
    <TableFrame label="Segments of the transcript">
      <thead>
        <tr>
          <th className={th}>#</th>
          <th className={th}>Captured on</th>
          <th className={th}>At</th>
          <th className={`${th} text-right`}>Lines</th>
          <th className={`${th} text-right`}>Size</th>
          <th className={`${th} text-right`}>Redacted</th>
          <th className={th}>Hash</th>
        </tr>
      </thead>
      <tbody>
        {trail.segment_list.map((s) => (
          <tr key={s.seq}>
            <td className={`${td} tempa-num`}>{s.seq}</td>
            <td className={td}>{s.trigger === "pull_request" ? "pull request" : "push"}</td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(s.created_at)}</td>
            <td className={`${td} tempa-num text-right`}>{s.entries}</td>
            <td className={`${td} tempa-num whitespace-nowrap text-right`}>{formatBytes(s.size_bytes)}</td>
            <td className={`${td} tempa-num text-right`}>{s.redactions}</td>
            <td className={td}>
              <Mono className="text-xs">{s.hash.slice(0, 16)}</Mono>
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

export default async function DecisionTrailPage({
  searchParams,
}: {
  searchParams: Promise<TimelineParams & { key?: string }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  const sp = await searchParams;
  const back = sp.key ? (
    <Link
      href={`/insights/work/item?${new URLSearchParams({ key: sp.key })}`}
      className="inline-flex items-center gap-1 text-sm text-fg-muted hover:text-fg"
    >
      <ArrowLeft className="size-4" aria-hidden strokeWidth={1.75} /> Work item
    </Link>
  ) : (
    <Link
      href={DECISION_TRAILS_HREF}
      className="inline-flex items-center gap-1 text-sm text-fg-muted hover:text-fg"
    >
      <ArrowLeft className="size-4" aria-hidden strokeWidth={1.75} /> Decision trails
    </Link>
  );
  if (!trailReader(me.roles)) {
    return <NoAccess section="The decision trail" roles={TRAIL_READERS} />;
  }
  if (!sp.id) {
    return (
      <>
        {back}
        <EmptyState title="No decision trail">
          Open one from a work item or the list of decision trails.
        </EmptyState>
      </>
    );
  }
  const id = sp.id;
  const [result, timeline] = await Promise.all([
    load((api) => api.decisionTrail(id)),
    load((api) => api.trailTimeline(id, timelineQuery(sp))),
  ]);
  if ("error" in result) {
    return (
      <>
        <div className="mb-3">{back}</div>
        {result.error.status === 403 && needsPlan(result.error.detail) ? (
          <PlanHint detail={result.error.detail} owner={tenantOwner(me.roles)} />
        ) : result.error.status === 404 ? (
          <EmptyState title="Decision trail not found">
            It may have been deleted after its retention.
          </EmptyState>
        ) : (
          <ApiErrorState error={result.error} what="the decision trail" />
        )}
      </>
    );
  }
  const trail = result.data;
  const commits = trail.commits;
  const download = (format: string) =>
    `/api/evidence/timeline?${new URLSearchParams({ id: trail.id, format })}`;
  return (
    <>
      <div className="mb-3">{back}</div>
      <PageHeader
        eyebrow="Decision trail"
        title={`${trail.repo}#${trail.pr_number}`}
        description="How this pull request came about, from the first prompt to the merge. Secrets are redacted; the texts are what the developer and the agent wrote. Your reading it is in the audit log."
      />
      <div className="flex flex-col gap-4">
        <Card
          title="Summary"
          actions={
            <a
              href={`/api/evidence/decision-trail?${new URLSearchParams({ id: trail.id })}`}
              className={`${secondaryButtonClass} inline-flex items-center gap-1.5`}
            >
              <Download className="size-4" aria-hidden strokeWidth={1.75} /> Export transcript
            </a>
          }
        >
          <Facts trail={trail} />
        </Card>
        {commits ? (
          <Card title="Commits" description={commitsSummary(commits)}>
            <PullRequestCommitTable commits={commits} trailId={trail.id} />
          </Card>
        ) : null}
        <Card title="Segments" description="One per capture: the pull request, then every push to it">
          <Segments trail={trail} />
        </Card>
        {"error" in timeline ? (
          <ApiErrorState error={timeline.error} what="the timeline" />
        ) : (
          <TimelineCard
            of={{ pullRequest: trail.id }}
            timeline={timeline.data}
            params={sp}
            actions={(["text", "json"] as const).map((format) => (
              <a
                key={format}
                href={download(format)}
                className={`${secondaryButtonClass} inline-flex items-center gap-1.5`}
              >
                <Download className="size-4" aria-hidden strokeWidth={1.75} />
                {format === "text" ? "Export to read" : "Export as data"}
              </a>
            ))}
          />
        )}
      </div>
    </>
  );
}
