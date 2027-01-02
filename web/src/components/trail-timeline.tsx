import Link from "next/link";
import type { ReactNode } from "react";
import {
  Badge,
  Card,
  EmptyState,
  Mono,
  buttonClass,
  cn,
  inputClass,
  labelClass,
  secondaryButtonClass,
} from "@/components/ui";
import { formatDate, formatTime } from "@/lib/format";
import { harnessLabel } from "@/lib/harness";
import { sessionHref } from "@/lib/session-trail";
import { shortSha } from "@/lib/trail-commits";
import {
  ENTRY_KINDS,
  type EntryKind,
  KIND_LABELS,
  PAGE,
  type Subject,
  type Timeline,
  type TimelineEntry,
  type TimelineParams,
  type TimelineQuery,
  type TimelineSession,
  actorLabel,
  brokenChains,
  entryHref,
  entryNotes,
  reasoningLabel,
  subjectPath,
  timelineHref,
  timelineQuery,
} from "@/lib/trail-timeline";

const TONE: Partial<Record<EntryKind, "ok" | "warn" | "err" | "strong">> = {
  prompt: "strong",
  reply: "strong",
  decision: "warn",
  declaration: "warn",
  missing: "err",
};
const MONO = new Set<EntryKind>(["edit", "command", "tool", "decision"]);
const linkClass = "text-fg underline underline-offset-2";

/** What somebody or something wrote, always as text: short as it is, long folded. */
export function Written({ text, mono, label }: { text: string; mono: boolean; label: string }) {
  const lines = text.split("\n").length;
  const body = (
    <pre
      tabIndex={0}
      aria-label={label}
      className={cn(
        "max-h-[32rem] overflow-auto rounded border border-line bg-bg-inset p-2 text-xs break-words whitespace-pre-wrap",
        mono ? "font-mono" : "font-sans",
      )}
    >
      {text}
    </pre>
  );
  if (lines <= 12 && text.length <= 1000) return body;
  return (
    <details>
      <summary className="cursor-pointer text-xs text-fg-muted">
        {label}: {lines} lines, {text.split("\n")[0]?.slice(0, 80)}
      </summary>
      {body}
    </details>
  );
}

function Cut({ length, href }: { length: number | null; href?: string }) {
  if (length === null || !href) return null;
  return (
    <p className="text-xs">
      <Link href={href} className={linkClass}>
        Open all {length.toLocaleString("en-GB")} characters
      </Link>
    </p>
  );
}

/** One entry: what it is, when, who or what it came from, its text and its result. */
export function EntryBody({ entry, href }: { entry: TimelineEntry; href?: string }) {
  const mono = MONO.has(entry.kind);
  const notes = entryNotes(entry);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="text-xs break-words text-fg-muted">
        {actorLabel(entry)}
        {entry.tool ? (
          <>
            {" · "}
            <Mono>{entry.tool}</Mono>
          </>
        ) : null}
        {notes.map((note) => ` · ${note}`)}
      </p>
      {entry.text ? <Written text={entry.text} mono={mono} label={KIND_LABELS[entry.kind]} /> : null}
      <Cut length={entry.length} {...(href ? { href } : {})} />
      {entry.result ? (
        <>
          <p className="text-xs text-fg-muted">
            {entry.result.error ? <Badge tone="err">failed</Badge> : "Result"}
          </p>
          <Written text={entry.result.text || "(no output)"} mono label="Result" />
          <Cut length={entry.result.length} {...(href ? { href } : {})} />
        </>
      ) : null}
    </div>
  );
}

function Entry({ entry, of }: { entry: TimelineEntry; of: Subject }) {
  const href = entryHref(of, entry.id);
  const label = KIND_LABELS[entry.kind];
  return (
    <li className="grid gap-1 border-b border-line/60 py-2 text-sm sm:grid-cols-[7.5rem_1fr] sm:gap-3">
      <div className="flex flex-wrap items-center gap-2 sm:flex-col sm:items-start sm:gap-1">
        <Badge tone={TONE[entry.kind] ?? "neutral"}>{label}</Badge>
        {entry.at ? (
          <time dateTime={entry.at} className="tempa-num text-xs text-fg-muted">
            {formatDate(entry.at)} {formatTime(entry.at)}
          </time>
        ) : null}
        <Link href={href} className="text-xs text-fg-muted underline underline-offset-2">
          Original<span className="sr-only"> record of this {label.toLowerCase()}</span>
        </Link>
      </div>
      <EntryBody entry={entry} href={href} />
    </li>
  );
}

function sessionName(session: TimelineSession): string {
  const by = session.captured_by ? `, ${session.captured_by}` : "";
  return `${harnessLabel(session.harness)}${by} (${session.session_id.slice(0, 12)})`;
}

function Kinds({ timeline, query }: { timeline: Timeline; query: TimelineQuery }) {
  return (
    <fieldset>
      <legend className={labelClass}>Show only</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {ENTRY_KINDS.filter((kind) => timeline.kinds[kind]).map((kind) => (
          <label key={kind} className="inline-flex items-center gap-1.5 text-sm">
            <input
              type="checkbox"
              name="kind"
              value={kind}
              defaultChecked={query.kind?.includes(kind) ?? false}
            />
            {KIND_LABELS[kind]} <span className="tempa-num text-fg-muted">{timeline.kinds[kind]}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function Choice({
  name,
  label,
  all,
  value,
  options,
}: {
  name: string;
  label: string;
  all: string;
  value?: string | undefined;
  options: { value: string; label: string }[];
}) {
  const known = !value || options.some((option) => option.value === value);
  return (
    <div className="min-w-0 grow">
      <label htmlFor={`timeline-${name}`} className={labelClass}>
        {label}
      </label>
      <select id={`timeline-${name}`} name={name} defaultValue={value ?? ""} className={inputClass}>
        <option value="">{all}</option>
        {known ? null : <option value={value}>{value}</option>}
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  );
}

/** A plain form: it works with a keyboard and without scripts, and its address can be shared. */
function Filters({
  of,
  timeline,
  query,
  workItem,
}: {
  of: Subject;
  timeline: Timeline;
  query: TimelineQuery;
  workItem?: string | undefined;
}) {
  const { path, id } = subjectPath(of);
  const filtered = Boolean(query.kind || query.session || query.commit);
  return (
    <form
      action={`${path}#timeline`}
      aria-label="Filter the timeline"
      className="flex flex-col gap-3 border-b border-line pb-3"
    >
      <input type="hidden" name="id" value={id} />
      {workItem ? <input type="hidden" name="key" value={workItem} /> : null}
      <Kinds timeline={timeline} query={query} />
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
        {"session" in of ? null : (
          <Choice
            name="session"
            label="Session"
            all="Every session"
            value={query.session}
            options={timeline.sessions.map((s) => ({ value: s.key, label: sessionName(s) }))}
          />
        )}
        <Choice
          name="commit"
          label="Work that led to commit"
          all="Every commit"
          value={query.commit}
          options={timeline.commits.map((sha) => ({ value: sha, label: shortSha(sha) }))}
        />
        <div className="flex gap-2">
          <button type="submit" className={buttonClass}>
            Filter
          </button>
          {filtered ? (
            <Link href={timelineHref(of, {}, 0)} className={secondaryButtonClass}>
              Show all
            </Link>
          ) : null}
        </div>
      </div>
    </form>
  );
}

function Sessions({ sessions, linked }: { sessions: TimelineSession[]; linked: boolean }) {
  return (
    <ul aria-label="Sessions in this timeline" className="flex flex-col gap-1 text-xs text-fg-muted">
      {sessions.map((s) => (
        <li key={s.key} className="break-words">
          {s.trail_id && linked ? (
            <Link href={sessionHref(s.trail_id)} className={linkClass}>
              {sessionName(s)}
            </Link>
          ) : (
            sessionName(s)
          )}
          {": "}
          {s.status.replaceAll("_", " ")} · reasoning {reasoningLabel(s)} · {s.not_shown} records of the
          harness itself not shown
        </li>
      ))}
    </ul>
  );
}

function Chains({ timeline }: { timeline: Timeline }) {
  const broken = brokenChains(timeline);
  if (!broken.length) {
    return (
      <p className="text-xs">
        <Badge tone="ok">hash chains intact</Badge>
      </p>
    );
  }
  return (
    <ul role="alert" className="flex flex-col gap-1 text-sm">
      {broken.map((text) => (
        <li key={text}>
          <Badge tone="err">hash chain broken</Badge> <span className="break-words">{text}</span>
        </li>
      ))}
    </ul>
  );
}

function Pages({ of, timeline, query }: { of: Subject; timeline: Timeline; query: TimelineQuery }) {
  const after = query.after ?? 0;
  if (!after && timeline.next_after === null) return null;
  return (
    <nav aria-label="Pages of the timeline" className="flex gap-2 pt-3">
      {after ? (
        <Link href={timelineHref(of, query, Math.max(0, after - PAGE))} className={secondaryButtonClass}>
          Earlier
        </Link>
      ) : null}
      {timeline.next_after !== null ? (
        <Link href={timelineHref(of, query, timeline.next_after)} className={secondaryButtonClass}>
          Later
        </Link>
      ) : null}
    </nav>
  );
}

/** The timeline with what it rests on, its filters and its pages. */
export function TimelineCard({
  of,
  timeline,
  params,
  actions,
}: {
  of: Subject;
  timeline: Timeline;
  params: TimelineParams & { key?: string };
  actions?: ReactNode;
}) {
  const query = timelineQuery(params);
  const start = query.after ?? 0;
  const shown = timeline.entries.length
    ? `${start + 1} to ${start + timeline.entries.length} of ${timeline.total} entries, oldest first`
    : `${timeline.total} entries`;
  return (
    <section id="timeline" aria-label="Timeline">
      <Card
        title="Timeline"
        description={shown}
        actions={<div className="flex flex-wrap gap-2">{actions}</div>}
      >
        <div className="flex flex-col gap-3">
          <p className="text-xs text-fg-muted">
            Only what was recorded, nothing is summarised here. Reasoning is what the harness kept of it, and
            no proof of why the model did something.
          </p>
          <Chains timeline={timeline} />
          {timeline.commits_reported ? null : (
            <p className="text-sm">
              <Badge tone="warn">commits not known</Badge> No computer reported which commits this pull
              request has.
            </p>
          )}
          <Sessions sessions={timeline.sessions} linked={!("session" in of)} />
          <Filters of={of} timeline={timeline} query={query} workItem={params.key} />
        </div>
        {timeline.entries.length ? (
          <ol className="flex flex-col" aria-label="What happened, oldest first">
            {timeline.entries.map((entry) => (
              <Entry key={entry.id} entry={entry} of={of} />
            ))}
          </ol>
        ) : (
          <EmptyState title="Nothing to show">No entry matches these filters.</EmptyState>
        )}
        <Pages of={of} timeline={timeline} query={query} />
      </Card>
    </section>
  );
}
