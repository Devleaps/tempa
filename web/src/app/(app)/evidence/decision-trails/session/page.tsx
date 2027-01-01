import { ArrowLeft, Download } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { ApiErrorState } from "@/components/api-error";
import { TrailTimeline } from "@/components/decision-trail";
import { PlanHint } from "@/components/decision-trail-plan";
import { NoAccess } from "@/components/no-access";
import { StatusBadge } from "@/components/session-trail";
import { SessionCommitTable } from "@/components/trail-commits";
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
import { formatBytes, needsPlan, trailHref } from "@/lib/decision-trail";
import { formatDateTime } from "@/lib/format";
import { DECISION_TRAILS_HREF, tenantOwner, trailReader } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import {
  STATUS,
  type SessionPart,
  type SessionTrailDetail,
  gapReason,
  missingLabel,
  sessionHref,
  sessionTimeline,
} from "@/lib/session-trail";

export const metadata: Metadata = { title: "Session trail" };
export const dynamic = "force-dynamic";

const TRAIL_READERS = `${rolesWith("decision_trail.read")} of the whole tenant`;

function PullRequests({ trail }: { trail: SessionTrailDetail }) {
  if (!trail.pull_requests.length) return "none";
  return (
    <ul>
      {trail.pull_requests.map((pr) => (
        <li key={pr.trail_id}>
          <Link href={trailHref({ id: pr.trail_id })} className="underline underline-offset-2">
            {pr.repo}#{pr.pr_number}
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Facts({ trail }: { trail: SessionTrailDetail }) {
  const v = trail.verification;
  const lost = [
    trail.missing_parts.length ? `parts that never arrived: ${missingLabel(trail.missing_parts)}` : null,
    trail.gaps ? `gaps reported by the CLI: ${trail.gaps}` : null,
  ].filter(Boolean);
  const facts: [string, ReactNode][] = [
    [
      "Status",
      <span key="status">
        <StatusBadge status={trail.status} /> {STATUS[trail.status].meaning}
      </span>,
    ],
    ["Missing", lost.join("; ") || "nothing known"],
    ["Repo", trail.repo ?? "—"],
    ["Branch", trail.branch ? <Mono>{trail.branch}</Mono> : "—"],
    ["Work item", trail.work_item ? <Mono>{trail.work_item}</Mono> : "—"],
    ["Pull requests", <PullRequests key="prs" trail={trail} />],
    ["Node", trail.node ? <Mono>{trail.node}</Mono> : "—"],
    ["Harness", trail.harness],
    ["Captured by", trail.captured_by ?? "—"],
    ["First capture", formatDateTime(trail.created_at)],
    ["Last capture", formatDateTime(trail.updated_at)],
    ["Kept until", formatDateTime(trail.retain_until)],
    [
      "Hash chain",
      v.ok ? (
        <Badge tone="ok">intact · {v.checked} parts</Badge>
      ) : (
        <Badge tone="err">
          broken at part {v.broken_at}: {v.reason}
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

function what(part: SessionPart): string {
  if (part.kind === "gap") return `missing: ${gapReason(part.reason)}`;
  if (part.kind === "end") return "the session ended";
  return part.agent_id ? `subagent ${part.agent_type ?? part.agent_id}` : "session";
}

function Parts({ parts }: { parts: SessionPart[] }) {
  return (
    <TableFrame label="Parts of the transcript">
      <thead>
        <tr>
          <th className={th}>#</th>
          <th className={th}>What</th>
          <th className={th}>Received</th>
          <th className={`${th} text-right`}>Lines</th>
          <th className={`${th} text-right`}>Size</th>
          <th className={`${th} text-right`}>Redacted</th>
          <th className={th}>Hash</th>
        </tr>
      </thead>
      <tbody>
        {parts.map((p) => (
          <tr key={p.seq}>
            <td className={`${td} tempa-num`}>{p.seq}</td>
            <td className={td}>{what(p)}</td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(p.created_at)}</td>
            <td className={`${td} tempa-num text-right`}>{p.entries}</td>
            <td className={`${td} tempa-num whitespace-nowrap text-right`}>{formatBytes(p.size_bytes)}</td>
            <td className={`${td} tempa-num text-right`}>{p.redactions}</td>
            <td className={td}>
              <Mono className="text-xs">{p.hash.slice(0, 16)}</Mono>
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

export default async function SessionTrailPage({
  searchParams,
}: {
  searchParams: Promise<{ id?: string; after?: string }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  if (!trailReader(me.roles)) {
    return <NoAccess section="The session trail" roles={TRAIL_READERS} />;
  }
  const sp = await searchParams;
  const back = (
    <div className="mb-3">
      <Link
        href={DECISION_TRAILS_HREF}
        className="inline-flex items-center gap-1 text-sm text-fg-muted hover:text-fg"
      >
        <ArrowLeft className="size-4" aria-hidden strokeWidth={1.75} /> Decision trails
      </Link>
    </div>
  );
  if (!sp.id) {
    return (
      <>
        {back}
        <EmptyState title="No session">Open one from the list of decision trails.</EmptyState>
      </>
    );
  }
  const id = sp.id;
  const after = /^\d{1,9}$/.test(sp.after ?? "") ? Number(sp.after) : 0;
  const [detail, content] = await Promise.all([
    load((api) => api.sessionTrail(id)),
    load((api) => api.sessionTrailContent(id, after)),
  ]);
  const error = "error" in detail ? detail.error : "error" in content ? content.error : undefined;
  if (error || "error" in detail || "error" in content) {
    return (
      <>
        {back}
        {error?.status === 403 && needsPlan(error.detail) ? (
          <PlanHint detail={error.detail} owner={tenantOwner(me.roles)} />
        ) : error?.status === 404 ? (
          <EmptyState title="Session trail not found">
            It may have been deleted after its retention.
          </EmptyState>
        ) : error ? (
          <ApiErrorState error={error} what="the session trail" />
        ) : null}
      </>
    );
  }
  const trail = detail.data;
  const entries = sessionTimeline(content.data, after);
  const next = content.data.next_after;
  return (
    <>
      {back}
      <PageHeader
        eyebrow="Session trail"
        title={trail.session_id}
        description="Everything the coding agent did in this session, with or without a pull request. Secrets are redacted; the transcript is what the developer and the agent wrote. Your reading it is in the audit log."
      />
      <div className="flex flex-col gap-4">
        <Card
          title="Summary"
          actions={
            <a
              href={`/api/evidence/session-trail?${new URLSearchParams({ id: trail.id })}`}
              className={`${secondaryButtonClass} inline-flex items-center gap-1.5`}
            >
              <Download className="size-4" aria-hidden strokeWidth={1.75} /> Export JSONL
            </a>
          }
        >
          <Facts trail={trail} />
        </Card>
        {trail.commits ? (
          <Card
            title="Commits"
            description="Reported by the developer's computer from git's own records"
            actions={
              trail.commits_verification && !trail.commits_verification.ok ? (
                <Badge tone="err">
                  hash chain broken at record {trail.commits_verification.broken_at}:{" "}
                  {trail.commits_verification.reason}
                </Badge>
              ) : undefined
            }
          >
            <SessionCommitTable commits={trail.commits} />
          </Card>
        ) : null}
        <Card title="Parts" description="One or more per turn, numbered by the CLI in the session's order">
          <Parts parts={trail.part_list} />
        </Card>
        <Card
          title="Timeline"
          description={`${entries.length} entries${after || next ? " on this page" : ""}, oldest first`}
          actions={
            next ? (
              <Link href={sessionHref(trail.id, next)} className={secondaryButtonClass}>
                Next parts
              </Link>
            ) : undefined
          }
        >
          <TrailTimeline entries={entries} />
        </Card>
      </div>
    </>
  );
}
