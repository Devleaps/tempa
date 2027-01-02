import Link from "next/link";
import { EmptyState, ExternalLink, Mono, TableFrame, td, th } from "@/components/ui";
import { type DecisionTrail, formatBytes, trailHref } from "@/lib/decision-trail";
import { formatDateTime } from "@/lib/format";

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

export function PullRequestLink({ trail }: { trail: DecisionTrail }) {
  return <ExternalLink href={trail.pr_url}>{trail.pr_url.replace(/^https:\/\//, "")}</ExternalLink>;
}
