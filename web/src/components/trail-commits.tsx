import Link from "next/link";
import type { ReactNode } from "react";
import { StatusBadge } from "@/components/session-trail";
import { Badge, EmptyState, Mono, TableFrame, buttonClass, inputClass, td, th } from "@/components/ui";
import { trailHref } from "@/lib/decision-trail";
import { formatDateTime } from "@/lib/format";
import { harnessLabel } from "@/lib/harness";
import { DECISION_TRAILS_HREF } from "@/lib/nav";
import { sessionHref } from "@/lib/session-trail";
import { KINDS } from "@/lib/trail-checks";
import {
  type CommitSession,
  type FoundCommit,
  type PullRequestCommits,
  ROLES,
  type SessionCommit,
  linkReason,
  shortSha,
} from "@/lib/trail-commits";

function Sha({ sha }: { sha: string }) {
  return (
    <span title={sha}>
      <Mono>{shortSha(sha)}</Mono>
    </span>
  );
}

function Sessions({ sessions }: { sessions: CommitSession[] }) {
  if (!sessions.length) return <Badge tone="warn">no session</Badge>;
  return (
    <ul className="flex flex-col gap-1">
      {sessions.map((s) => (
        <li key={s.trail_id}>
          <Link href={sessionHref(s.trail_id)} className="text-fg underline underline-offset-2">
            <Mono>{s.session_id.slice(0, 12)}</Mono>
          </Link>{" "}
          <StatusBadge status={s.status} />
          <span className="block text-xs text-fg-muted">
            {harnessLabel(s.harness)}
            {s.captured_by ? ` · ${s.captured_by}` : ""} · {linkReason(s)}
          </span>
        </li>
      ))}
    </ul>
  );
}

function Table({ label, columns, children }: { label: string; columns: string[]; children: ReactNode }) {
  return (
    <TableFrame label={label}>
      <thead>
        <tr>
          {columns.map((column) => (
            <th key={column} className={th}>
              {column}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>{children}</tbody>
    </TableFrame>
  );
}

/** How many of a pull request's commits no session is linked to, for the card's heading. */
export function commitsSummary(commits: PullRequestCommits): string {
  if (!commits.reported) return "Not reported";
  const count = `${commits.commits.length}${commits.truncated ? " newest" : ""} commits${commits.base ? ` on top of ${commits.base}` : ""}`;
  const unlinked = commits.unlinked ? `${commits.unlinked} without a session` : "all with a session";
  return `${count} · ${unlinked}${commits.reported_at ? ` · as of ${formatDateTime(commits.reported_at)}` : ""}`;
}

/** A pull request's commits with their sessions, and what it was merged as. */
export function PullRequestCommitTable({
  commits,
  trailId,
}: {
  commits: PullRequestCommits;
  trailId: string;
}) {
  if (!commits.reported) {
    return (
      <EmptyState title="Commits not known">
        No computer reported which commits this pull request has. The Tempa CLI does so from the version that
        links sessions to commits.
      </EmptyState>
    );
  }
  const { verification: v } = commits;
  return (
    <div className="flex flex-col gap-3">
      <Table label="Commits of the pull request" columns={["Commit", "Committed", "Sessions"]}>
        {commits.commits.map((c) => (
          <tr key={c.sha}>
            <td className={td}>
              <Link
                href={`${trailHref({ id: trailId }, null, c.sha)}#timeline`}
                className="text-fg underline underline-offset-2"
              >
                <Sha sha={c.sha} />
              </Link>{" "}
              {c.merge ? <Badge tone="neutral">merge</Badge> : null}
            </td>
            <td className={`${td} whitespace-nowrap`}>
              {c.committed_at ? formatDateTime(c.committed_at) : "—"}
            </td>
            <td className={td}>
              <Sessions sessions={c.sessions} />
              {c.declaration ? (
                <span className="mt-1 block text-xs break-words text-fg-muted">
                  {KINDS[c.declaration.kind].label}, declared by {c.declaration.created_by}:{" "}
                  {c.declaration.reason}
                </span>
              ) : null}
            </td>
          </tr>
        ))}
      </Table>
      {commits.merged_as.length ? (
        <p className="text-sm text-fg-muted">
          Merged as ({commits.merged_as[0]?.how}):{" "}
          {commits.merged_as.map((m, i) => (
            <span key={m.sha}>
              {i ? ", " : ""}
              <Sha sha={m.sha} />
            </span>
          ))}
        </p>
      ) : null}
      {v.ok ? null : (
        <p role="alert">
          <Badge tone="err">
            hash chain broken at record {v.broken_at}: {v.reason}
          </Badge>
        </p>
      )}
    </div>
  );
}

/** The commits one session is linked to. */
export function SessionCommitTable({ commits }: { commits: SessionCommit[] }) {
  if (!commits.length) {
    return <EmptyState title="No commit">No commit is linked to this session.</EmptyState>;
  }
  return (
    <Table
      label="Commits linked to this session"
      columns={["Commit", "Repo", "Branch", "Committed", "Linked because"]}
    >
      {commits.map((c) => (
        <tr key={c.hash}>
          <td className={td}>
            <Sha sha={c.sha} />
          </td>
          <td className={`${td} break-all`}>{c.repo}</td>
          <td className={`${td} break-all`}>{c.branch ? <Mono>{c.branch}</Mono> : "—"}</td>
          <td className={`${td} whitespace-nowrap`}>
            {c.committed_at ? formatDateTime(c.committed_at) : "—"}
          </td>
          <td className={td}>{linkReason(c)}</td>
        </tr>
      ))}
    </Table>
  );
}

/** Look a commit up; `value` is what was typed, `invalid` that it cannot be a commit id. */
export function CommitSearch({ value, invalid }: { value?: string; invalid: boolean }) {
  return (
    <form
      role="search"
      action={DECISION_TRAILS_HREF}
      className="flex flex-col gap-2 sm:flex-row sm:items-end"
    >
      <div className="grow">
        <label htmlFor="commit" className="mb-1 block text-xs text-fg-muted">
          Commit
        </label>
        <input
          id="commit"
          name="commit"
          defaultValue={value}
          placeholder="the commit's id, at least 7 characters"
          autoComplete="off"
          spellCheck={false}
          aria-invalid={invalid}
          aria-describedby={invalid ? "commit-error" : undefined}
          className={inputClass}
        />
        {invalid ? (
          <p id="commit-error" className="mt-1 text-xs text-err">
            A commit id has 7 to 64 characters, 0 to 9 and a to f.
          </p>
        ) : null}
      </div>
      <button type="submit" className={buttonClass}>
        Find its sessions
      </button>
    </form>
  );
}

export function FoundCommits({ commits }: { commits: FoundCommit[] }) {
  if (!commits.length) {
    return (
      <EmptyState title="Nothing names this commit">
        No session is linked to it and no pull request trail has it: it was made by hand, outside Tempa, or
        before sessions were linked to commits.
      </EmptyState>
    );
  }
  return (
    <Table label="Commits found" columns={["Commit", "Repo", "Sessions", "Pull requests"]}>
      {commits.map((c) => (
        <tr key={`${c.repo} ${c.sha}`}>
          <td className={td}>
            <Sha sha={c.sha} />
          </td>
          <td className={`${td} break-all`}>{c.repo}</td>
          <td className={td}>
            <Sessions sessions={c.sessions} />
          </td>
          <td className={td}>
            {c.pull_requests.length
              ? c.pull_requests.map((pr) => (
                  <div key={pr.trail_id}>
                    <Link
                      href={trailHref({ id: pr.trail_id }, null, c.sha)}
                      className="break-all text-fg underline underline-offset-2"
                    >
                      {pr.repo}#{pr.pr_number}
                    </Link>
                    <span className="block text-xs text-fg-muted">{ROLES[pr.role]}</span>
                  </div>
                ))
              : "—"}
          </td>
        </tr>
      ))}
    </Table>
  );
}
