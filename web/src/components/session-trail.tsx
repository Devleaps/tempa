import Link from "next/link";
import { Badge, EmptyState, Mono, TableFrame, td, th } from "@/components/ui";
import { formatBytes } from "@/lib/decision-trail";
import { formatDateTime } from "@/lib/format";
import { STATUS, type SessionStatus, type SessionTrail, sessionHref } from "@/lib/session-trail";

/** Whether everything of the session is here; the meaning is in the title. */
export function StatusBadge({ status }: { status: SessionStatus }) {
  const { label, tone, meaning } = STATUS[status];
  return (
    <span title={meaning}>
      <Badge tone={tone}>{label}</Badge>
    </span>
  );
}

/** The tenant's session trails: one row per session, linking to its trail. */
export function SessionTable({ sessions }: { sessions: SessionTrail[] }) {
  if (!sessions.length) {
    return (
      <EmptyState title="No session yet">
        A session is kept after its first turn, in a repo whose node turns the decision trail on.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="Decision trails per session">
      <thead>
        <tr>
          <th className={th}>Session</th>
          <th className={th}>Repo</th>
          <th className={th}>Work item</th>
          <th className={th}>Captured by</th>
          <th className={th}>Status</th>
          <th className={th}>Last capture</th>
          <th className={`${th} text-right`}>Size</th>
          <th className={th}>Commit or pull request</th>
          <th className={th}>Kept until</th>
        </tr>
      </thead>
      <tbody>
        {sessions.map((s) => (
          <tr key={s.id}>
            <td className={td}>
              <Link href={sessionHref(s.id)} className="text-fg underline underline-offset-2">
                <Mono>{s.session_id.slice(0, 12)}</Mono>
              </Link>
            </td>
            <td className={`${td} break-all`}>{s.repo ?? "—"}</td>
            <td className={`${td} break-all`}>{s.work_item ? <Mono>{s.work_item}</Mono> : "—"}</td>
            <td className={`${td} break-all`}>{s.captured_by ?? "—"}</td>
            <td className={`${td} whitespace-nowrap`}>
              <StatusBadge status={s.status} />
            </td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(s.updated_at)}</td>
            <td className={`${td} tempa-num whitespace-nowrap text-right`}>{formatBytes(s.size_bytes)}</td>
            <td className={td}>{s.linked ? "yes" : "none"}</td>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(s.retain_until)}</td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}
