import { ArrowLeft } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { PlanHint } from "@/components/decision-trail-plan";
import { NoAccess } from "@/components/no-access";
import { EntryBody, Written } from "@/components/trail-timeline";
import { Card, EmptyState, Mono, PageHeader } from "@/components/ui";
import { needsPlan } from "@/lib/decision-trail";
import { formatDate, formatTime } from "@/lib/format";
import { tenantOwner, trailReader } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { KIND_LABELS, type OpenedEntry, type Subject, timelineHref } from "@/lib/trail-timeline";

export const metadata: Metadata = { title: "Timeline entry" };
export const dynamic = "force-dynamic";

const TRAIL_READERS = `${rolesWith("decision_trail.read")} of the whole tenant`;
const CLOCKS = { computer: "the developer's computer", tempa: "Tempa", host: "the Git host" };

function Original({ original }: { original: OpenedEntry["originals"][number] }) {
  const { part, line, record } = original;
  const where = original.chain === "session" ? "Part" : "Segment";
  const facts: [string, string][] = [
    ["Content hash", part.content_sha256 ?? "none"],
    ["Hash", part.hash],
    ["Hash before it", part.prev_hash],
  ];
  return (
    <Card
      title={`${where} ${part.seq}${line ? `, line ${line}` : ""}`}
      description="As it is stored, with the hashes its place in the chain rests on"
    >
      <dl className="mb-3 grid gap-x-4 gap-y-1 text-xs sm:grid-cols-[auto_1fr]">
        {facts.map(([term, value]) => (
          <div key={term} className="contents">
            <dt className="text-fg-muted">{term}</dt>
            <dd className="min-w-0">
              <Mono className="break-all">{value}</Mono>
            </dd>
          </div>
        ))}
      </dl>
      {line ? <Written text={JSON.stringify(record, null, 2)} mono label="Original record" /> : null}
    </Card>
  );
}

export default async function TimelineEntryPage({
  searchParams,
}: {
  searchParams: Promise<{ trail?: string; session?: string; entry?: string }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  if (!trailReader(me.roles)) return <NoAccess section="The timeline" roles={TRAIL_READERS} />;
  const { trail, session, entry } = await searchParams;
  const of: Subject | null = session ? { session } : trail ? { pullRequest: trail } : null;
  if (!of || !entry) {
    return <EmptyState title="No entry">Open one from the timeline of a decision trail.</EmptyState>;
  }
  const result = await load((api) =>
    "session" in of
      ? api.sessionTimelineEntry(of.session, entry)
      : api.trailTimelineEntry(of.pullRequest, entry),
  );
  const back = (
    <div className="mb-3">
      <Link
        href={timelineHref(of, {}, 0)}
        className="inline-flex items-center gap-1 text-sm text-fg-muted hover:text-fg"
      >
        <ArrowLeft className="size-4" aria-hidden strokeWidth={1.75} /> Timeline
      </Link>
    </div>
  );
  if ("error" in result) {
    const { error } = result;
    return (
      <>
        {back}
        {error.status === 403 && needsPlan(error.detail) ? (
          <PlanHint detail={error.detail} owner={tenantOwner(me.roles)} />
        ) : error.status === 404 ? (
          <EmptyState title="Entry not found">
            The trail may have been deleted after its retention.
          </EmptyState>
        ) : (
          <ApiErrorState error={error} what="the entry" />
        )}
      </>
    );
  }
  const { entry: found, originals } = result.data;
  const at = found.at
    ? `${formatDate(found.at)} ${formatTime(found.at)}${found.clock ? `, by the clock of ${CLOCKS[found.clock]}` : ""}`
    : "No time recorded";
  return (
    <>
      {back}
      <PageHeader eyebrow="Timeline entry" title={KIND_LABELS[found.kind]} description={at} />
      <div className="flex flex-col gap-4">
        <Card title="Entry">
          <EntryBody entry={found} />
        </Card>
        {originals.map((original) => (
          <Original key={`${original.part.seq}.${original.line}`} original={original} />
        ))}
        {originals.length ? null : (
          <p className="text-sm text-fg-muted">
            This comes from Tempa&apos;s own records, not from a transcript.
          </p>
        )}
      </div>
    </>
  );
}
