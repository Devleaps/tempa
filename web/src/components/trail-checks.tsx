import Link from "next/link";
import type { ReactNode } from "react";
import { Badge, EmptyState, ExternalLink, Mono, TableFrame, td, th } from "@/components/ui";
import { formatDateTime } from "@/lib/format";
import { shortSha } from "@/lib/trail-commits";
import {
  type CheckResult,
  type CheckedCommit,
  type CheckedRepo,
  type Declaration,
  KINDS,
  OUTCOMES,
  STATUSES,
  type TrailCheck,
  VALUES,
  checkHref,
  enforcement,
  resultLabel,
} from "@/lib/trail-checks";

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

export function ResultBadge({ result }: { result: CheckResult | null }) {
  const { label, tone } = resultLabel(result);
  return <Badge tone={tone}>{label}</Badge>;
}

/** The pull requests with what the check said last. */
export function CheckTable({ checks }: { checks: TrailCheck[] }) {
  if (!checks.length) {
    return (
      <EmptyState title="No pull request checked yet">
        A pull request shows here once its repo&apos;s Git host is connected and the decision trail is on for
        the repo&apos;s team.
      </EmptyState>
    );
  }
  return (
    <Table label="Checked pull requests" columns={["Pull request", "Check", "Commits", "State", "Last look"]}>
      {checks.map((check) => (
        <tr key={check.id}>
          <td className={td}>
            <Link href={checkHref(check.id)} className="text-fg underline underline-offset-2">
              {check.repo} #{check.pr_number}
            </Link>
          </td>
          <td className={td}>
            <ResultBadge result={check.result} />
            {check.result ? (
              <span className="block text-xs text-fg-muted">{check.result.description}</span>
            ) : null}
          </td>
          <td className={td}>{check.commit_count}</td>
          <td className={td}>
            {STATUSES[check.status]}
            {check.bypassed ? (
              <span className="block text-xs text-warn">branch policies bypassed</span>
            ) : null}
          </td>
          <td className={td}>{formatDateTime(check.checked_at)}</td>
        </tr>
      ))}
    </Table>
  );
}

/** The repos the check applies to, with the setting and whether the host holds a merge up for it. */
export function RepoTable({ repos }: { repos: CheckedRepo[] }) {
  if (!repos.length) {
    return (
      <EmptyState title="No repo is checked">
        The check applies to repos that a team registers and that have the decision trail on, in a connected
        organisation.
      </EmptyState>
    );
  }
  return (
    <Table label="Checked repos" columns={["Repo", "Setting", "Required on the default branch"]}>
      {repos.map((repo) => {
        const { label, tone } = enforcement(repo);
        return (
          <tr key={repo.repo}>
            <td className={td}>{repo.repo}</td>
            <td className={td}>
              {VALUES[repo.value]}
              <span className="block text-xs text-fg-muted">
                {repo.set_by ? `set by ${repo.set_by}` : "the default"}
              </span>
            </td>
            <td className={td}>
              <Badge tone={tone}>{label}</Badge>
              {repo.default_branch ? (
                <span className="block text-xs text-fg-muted">{repo.default_branch}</span>
              ) : null}
            </td>
          </tr>
        );
      })}
    </Table>
  );
}

export function CheckedCommitTable({ commits }: { commits: CheckedCommit[] }) {
  return (
    <Table label="Commits of the pull request" columns={["Commit", "Accounted for by"]}>
      {commits.map(({ sha, outcome }) => (
        <tr key={sha}>
          <td className={td}>
            <span title={sha}>
              <Mono>{shortSha(sha)}</Mono>
            </span>
          </td>
          <td className={td}>
            <Badge tone={OUTCOMES[outcome].tone}>{OUTCOMES[outcome].label}</Badge>
            <span className="block text-xs text-fg-muted">{OUTCOMES[outcome].help}</span>
          </td>
        </tr>
      ))}
    </Table>
  );
}

export function Declarations({ declarations }: { declarations: Declaration[] }) {
  if (!declarations.length) return <p className="text-sm text-fg-muted">None.</p>;
  return (
    <ul className="flex flex-col gap-3">
      {declarations.map((d) => (
        <li key={d.id} className="text-sm">
          <span className="font-medium">{KINDS[d.kind].label}</span>{" "}
          <span className="text-fg-muted">
            {d.created_by}, {formatDateTime(d.created_at)}
          </span>
          <p className="break-words whitespace-pre-wrap">{d.reason}</p>
          <p className="text-xs text-fg-muted">{d.commits.map(shortSha).join(", ")}</p>
        </li>
      ))}
    </ul>
  );
}

/** What the check said, the newest first. */
export function CheckHistory({ history }: { history: CheckResult[] }) {
  return (
    <ol className="flex flex-col gap-2 text-sm">
      {history.map((result) => (
        <li key={`${result.created_at} ${result.state}`} className="flex flex-wrap items-baseline gap-2">
          <span className="text-fg-muted">{formatDateTime(result.created_at)}</span>
          <ResultBadge result={result} />
          <span className="min-w-0 break-words">{result.description}</span>
          <span className="text-xs text-fg-muted">
            {result.value}, {result.set_by ? `set by ${result.set_by}` : "the default"} · up to{" "}
            {shortSha(result.head_sha)}
          </span>
        </li>
      ))}
    </ol>
  );
}

export function PullRequestTitle({ check }: { check: TrailCheck }) {
  return (
    <ExternalLink href={check.pr_url}>
      {check.repo} #{check.pr_number}
    </ExternalLink>
  );
}
