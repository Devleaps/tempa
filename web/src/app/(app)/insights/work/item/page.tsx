import { ArrowLeft } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { ApiErrorState } from "@/components/api-error";
import { TrailTable } from "@/components/decision-trail";
import { PlanHint } from "@/components/decision-trail-plan";
import { StepBar } from "@/components/step-bar";
import {
  Badge,
  Card,
  EmptyState,
  ExternalLink,
  Mono,
  PageHeader,
  TableFrame,
  cn,
  td,
  th,
} from "@/components/ui";
import type { Me, WorkItemLog } from "@/lib/api-types";
import { needsPlan } from "@/lib/decision-trail";
import { formatDate, formatDateTime, formatTime } from "@/lib/format";
import { tenantOwner, trailReader } from "@/lib/nav";
import { getViewer, load } from "@/lib/server-api";
import {
  describeEvent,
  eventPerson,
  formatCost,
  formatDuration,
  itemLabel,
  logRows,
  peopleLabel,
  stepLabel,
} from "@/lib/work";

export const metadata: Metadata = { title: "Work item log" };
export const dynamic = "force-dynamic";

function seconds(from: string | null, to: string | null): number {
  return from && to ? Math.max(0, (Date.parse(to) - Date.parse(from)) / 1000) : 0;
}

function Summary({ log }: { log: WorkItemLog }) {
  const facts: [string, ReactNode][] = [
    ["Team", log.team ? <Mono>{log.team}</Mono> : "—"],
    ["People", peopleLabel(log)],
    [
      "Status",
      log.delivered_at ? (
        <>Delivered {formatDateTime(log.delivered_at)}</>
      ) : log.step ? (
        <>
          {stepLabel(log.step.step)}
          {log.step.sub_step ? <> · {stepLabel(log.step.sub_step)}</> : null}
        </>
      ) : (
        "Not started"
      ),
    ],
    ["Worked on", `${formatDateTime(log.first_at)} to ${formatDateTime(log.last_at)}`],
    ["Elapsed", formatDuration(seconds(log.first_at, log.delivered_at ?? log.last_at))],
    ["Sessions", String(log.sessions.length)],
    ["Cost", formatCost(log.cost_usd)],
  ];
  return (
    <div className="grid gap-4 lg:grid-cols-[2fr_3fr]">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
        {facts.map(([term, value]) => (
          <div key={term} className="contents">
            <dt className="text-fg-muted">{term}</dt>
            <dd className="min-w-0 break-words text-fg">{value}</dd>
          </div>
        ))}
      </dl>
      <div>
        <p className="mb-2 text-xs font-medium text-fg-muted">Time per step</p>
        <StepBar steps={log.steps} />
      </div>
    </div>
  );
}

function Sessions({ log }: { log: WorkItemLog }) {
  return (
    <TableFrame label="Sessions on this work item">
      <thead>
        <tr>
          <th className={th}>Who</th>
          <th className={th}>From</th>
          <th className={th}>To</th>
          <th className={`${th} text-right`}>Events</th>
          <th className={`${th} text-right`}>Cost</th>
        </tr>
      </thead>
      <tbody>
        {log.sessions.map((s) => (
          <tr key={s.session}>
            <td className={td}>{eventPerson(s)}</td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(s.first_at)}</td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(s.last_at)}</td>
            <td className={`${td} tempa-num text-right`}>{s.events}</td>
            <td className={`${td} tempa-num whitespace-nowrap text-right`}>{formatCost(s.cost_usd)}</td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

function Timeline({ log, notableOnly }: { log: WorkItemLog; notableOnly: boolean }) {
  const rows = logRows(log.events, notableOnly);
  if (!rows.length) {
    return <EmptyState title="Nothing to show">No events of this kind on this work item.</EmptyState>;
  }
  let day = "";
  return (
    <ol className="flex flex-col" aria-label="What happened, oldest first">
      {rows.map((row, i) => {
        const at = row.type === "step" ? row.at : row.event.at;
        const today = formatDate(at);
        const newDay = today !== day;
        day = today;
        const dayLine = newDay ? (
          <li key={`day-${i}`} className="pb-1 pt-3 text-xs font-medium text-fg-subtle first:pt-0">
            {today}
          </li>
        ) : null;
        if (row.type === "step") {
          return [
            dayLine,
            <li key={i} className="mt-3 flex items-center gap-2 border-b border-line pb-1 first:mt-0">
              <span className="text-sm font-semibold text-fg">{stepLabel(row.step)}</span>
              {row.subStep ? <Badge tone="strong">{stepLabel(row.subStep)}</Badge> : null}
              <span className="ml-auto text-xs text-fg-muted">
                <time dateTime={row.at ?? undefined}>{formatTime(row.at)}</time> · {row.person}
              </span>
            </li>,
          ];
        }
        const e = row.event;
        const what = describeEvent(e);
        return [
          dayLine,
          <li
            key={i}
            className={cn(
              "grid grid-cols-[4.5rem_1fr] gap-x-3 border-b border-line/60 py-1.5 text-sm sm:grid-cols-[4.5rem_10rem_1fr]",
              e.notable ? "text-fg" : "text-fg-muted",
            )}
          >
            <time dateTime={e.at ?? undefined} className="tempa-num text-xs leading-5 text-fg-muted">
              {formatTime(e.at)}
            </time>
            <span className="hidden truncate text-xs leading-5 sm:block" title={eventPerson(e)}>
              {eventPerson(e)}
            </span>
            <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span className="break-words">{what.label}</span>
              {what.badge ? <Badge tone={what.tone ?? "neutral"}>{what.badge}</Badge> : null}
              {what.detail ? <Mono className="text-xs text-fg-muted">{what.detail}</Mono> : null}
              <span className="text-xs text-fg-subtle sm:hidden">{eventPerson(e)}</span>
            </span>
          </li>,
        ];
      })}
    </ol>
  );
}

/**
 * The decision trails of the work item's pull requests (#678), for auditors and platform owners of the whole
 * tenant only: hidden for everyone else, and without the plan an upgrade hint for platform owners.
 */
async function DecisionTrails({ me, itemKey }: { me: Me; itemKey: string }) {
  if (!trailReader(me.roles)) return null;
  const result = await load((api) => api.decisionTrails({ work_item: itemKey }));
  if ("error" in result) {
    if (result.error.status === 403 && needsPlan(result.error.detail)) {
      return <PlanHint detail={result.error.detail} owner={tenantOwner(me.roles)} />;
    }
    return <ApiErrorState error={result.error} what="the decision trail" />;
  }
  return (
    <Card
      id="decision-trail"
      title="Decision trail"
      description="The agent's complete history for each pull request of this work item · every read is in the audit log"
    >
      <TrailTable trails={result.data.trails} workItem={itemKey} />
    </Card>
  );
}

export default async function WorkItemPage({
  searchParams,
}: {
  searchParams: Promise<{ key?: string; node?: string; only?: string }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  const sp = await searchParams;
  const key = sp.key ?? "";
  const notableOnly = sp.only === "notable";
  const back = (
    <Link
      href="/insights/work?view=kanban"
      className="inline-flex items-center gap-1 text-sm text-fg-muted hover:text-fg"
    >
      <ArrowLeft className="size-4" aria-hidden strokeWidth={1.75} /> Work board
    </Link>
  );
  if (!key) {
    return (
      <>
        {back}
        <EmptyState title="No work item">Open a work item from the work board.</EmptyState>
      </>
    );
  }
  const result = await load((api) => api.workItem({ key, ...(sp.node ? { node: sp.node } : {}) }));
  if ("error" in result) {
    return (
      <>
        {back}
        {result.error.status === 404 ? (
          <EmptyState title="Work item not found">
            No events for <Mono>{key}</Mono> in your part of the tree. A developer sees only the work items
            they worked on themselves.
          </EmptyState>
        ) : (
          <ApiErrorState error={result.error} what="the work item log" />
        )}
      </>
    );
  }
  const log = result.data;
  const filterHref = (only: boolean) =>
    `/insights/work/item?${new URLSearchParams({ key, ...(sp.node ? { node: sp.node } : {}), ...(only ? { only: "notable" } : {}) })}`;
  return (
    <>
      <div className="mb-3">{back}</div>
      <PageHeader
        eyebrow="Work item"
        title={itemLabel(log.item)}
        description={
          log.item.url ? (
            <ExternalLink href={log.item.url}>{log.item.url.replace(/^https:\/\//, "")}</ExternalLink>
          ) : (
            "Everything that happened on this work item, from the sessions that worked on it."
          )
        }
      />
      <div className="flex flex-col gap-4">
        <Card title="Summary">
          <Summary log={log} />
        </Card>
        <Card title="Sessions" description="Each Claude Code session that worked on it">
          <Sessions log={log} />
        </Card>
        <Card
          id="work-log"
          title="What happened"
          description={`${log.events.length} events, oldest first · no prompt text or commands, only what kind of thing happened${log.truncated ? " · the first 5,000" : ""}`}
          actions={
            <div
              className="flex rounded-full border border-line bg-bg-inset p-1"
              role="group"
              aria-label="Events"
            >
              {[
                { only: false, label: "All events" },
                { only: true, label: "Notable" },
              ].map((o) => (
                <Link
                  key={o.label}
                  href={filterHref(o.only)}
                  aria-current={notableOnly === o.only ? "true" : undefined}
                  className={cn(
                    "rounded-full px-3 py-1.5 text-xs font-semibold",
                    notableOnly === o.only ? "bg-accent text-on-accent" : "text-fg-muted hover:text-fg",
                  )}
                >
                  {o.label}
                </Link>
              ))}
            </div>
          }
        >
          <Timeline log={log} notableOnly={notableOnly} />
        </Card>
        <DecisionTrails me={me} itemKey={key} />
      </div>
    </>
  );
}
