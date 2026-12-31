import Link from "next/link";
import { Badge, EmptyState, ExternalLink, Mono, TableFrame, cn, td, th } from "@/components/ui";
import {
  type DecisionTrail,
  ENTRY_LABELS,
  type EntryKind,
  type TrailEntry,
  formatBytes,
  trailHref,
} from "@/lib/decision-trail";
import { formatDateTime, formatTime } from "@/lib/format";

/** The trails of a work item or the tenant: one row per pull request, linking to its trail. */
export function TrailTable({ trails, workItem }: { trails: DecisionTrail[]; workItem?: string | null }) {
  if (!trails.length) {
    return (
      <EmptyState title="No decision trail">
        No pull request with a decision trail yet. One is kept when an agent creates a pull request in a repo
        whose node turns the decision trail on.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="Decision trails per pull request">
      <thead>
        <tr>
          <th className={th}>Pull request</th>
          <th className={th}>Work item</th>
          <th className={th}>Captured by</th>
          <th className={th}>Last capture</th>
          <th className={`${th} text-right`}>Segments</th>
          <th className={`${th} text-right`}>Size</th>
          <th className={th}>Kept until</th>
        </tr>
      </thead>
      <tbody>
        {trails.map((t) => (
          <tr key={t.id}>
            <td className={`${td} break-all`}>
              <Link
                href={trailHref(t, workItem ?? t.work_item)}
                className="text-fg underline underline-offset-2"
              >
                {t.repo}#{t.pr_number}
              </Link>
            </td>
            <td className={`${td} break-all`}>{t.work_item ? <Mono>{t.work_item}</Mono> : "—"}</td>
            <td className={`${td} break-all`}>{t.captured_by ?? "—"}</td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(t.updated_at)}</td>
            <td className={`${td} tempa-num text-right`}>{t.segments}</td>
            <td className={`${td} tempa-num whitespace-nowrap text-right`}>{formatBytes(t.size_bytes)}</td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(t.retain_until)}</td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

const TONE: Record<EntryKind, "neutral" | "ok" | "warn" | "err" | "strong"> = {
  prompt: "strong",
  answer: "neutral",
  thinking: "neutral",
  tool_call: "neutral",
  tool_result: "neutral",
  decision: "warn",
  missing: "err",
  other: "neutral",
};

/** Text that can be long (a tool's full output): folded, never cut. */
function Long({ text, mono }: { text: string; mono?: boolean }) {
  const lines = text.split("\n");
  const body = (
    <pre
      className={cn(
        "max-h-[32rem] overflow-auto whitespace-pre-wrap break-words rounded border border-line bg-bg-inset p-2 text-xs",
        mono ? "font-mono" : "font-sans",
      )}
    >
      {text}
    </pre>
  );
  if (lines.length <= 12 && text.length <= 1500) return body;
  return (
    <details>
      <summary className="cursor-pointer text-xs text-fg-muted">
        {lines.length} lines, {formatBytes(new TextEncoder().encode(text).length)}: show all
      </summary>
      {body}
    </details>
  );
}

/** The trail as a readable timeline, oldest first: prompts, answers, tool calls in full, Tempa's decisions. */
export function TrailTimeline({ entries }: { entries: TrailEntry[] }) {
  if (!entries.length) {
    return <EmptyState title="Nothing to show">The transcript has no records this page can read.</EmptyState>;
  }
  return (
    <ol className="flex flex-col" aria-label="The agent's history, oldest first">
      {entries.map((e, i) => (
        <li
          key={i}
          className="grid gap-1 border-b border-line/60 py-2 text-sm sm:grid-cols-[6rem_1fr] sm:gap-3"
        >
          <div className="flex items-center gap-2 sm:flex-col sm:items-start">
            <Badge tone={e.error ? "err" : TONE[e.kind]}>{ENTRY_LABELS[e.kind]}</Badge>
            {e.at ? (
              <time dateTime={e.at} className="tempa-num text-xs text-fg-muted">
                {formatTime(e.at)}
              </time>
            ) : null}
          </div>
          <div className="min-w-0">
            {e.agent ? <p className="text-xs text-fg-muted">Subagent {e.agent}</p> : null}
            {e.kind === "tool_call" ? (
              <>
                <Mono className="text-xs font-semibold">{e.tool}</Mono>
                {e.input ? <Long text={e.input} mono /> : null}
              </>
            ) : e.kind === "tool_result" || e.kind === "decision" ? (
              <>
                {e.tool ? <span className="text-xs text-fg-muted">{e.tool}</span> : null}
                <Long text={e.text} mono />
              </>
            ) : (
              <Long text={e.text} />
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}

export function PullRequestLink({ trail }: { trail: DecisionTrail }) {
  return <ExternalLink href={trail.pr_url}>{trail.pr_url.replace(/^https:\/\//, "")}</ExternalLink>;
}
