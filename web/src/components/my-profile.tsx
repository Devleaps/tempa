import Link from "next/link";
import type { MyDecision } from "@/lib/api-types";
import { formatDateTime } from "@/lib/format";
import { harnessLabel } from "@/lib/harness";
import { MY_DECISIONS_HREF } from "@/lib/nav";
import { Badge, EmptyState, Mono, TableFrame, td, th } from "./ui";

/**
 * My profile's recent decisions (TEMPA-258): the viewer's newest denies and asks with why, in words. Asking
 * for an exception is on My decisions.
 */
export function RecentDecisions({ decisions }: { decisions: readonly MyDecision[] }) {
  if (!decisions.length) {
    return (
      <EmptyState title="Nothing denied">Tempa did not deny or question any of your calls lately.</EmptyState>
    );
  }
  return (
    <>
      <TableFrame label="My latest decisions">
        <thead>
          <tr>
            <th className={th}>When</th>
            <th className={th}>Tool</th>
            <th className={th}>Decision</th>
            <th className={th}>Why</th>
          </tr>
        </thead>
        <tbody>
          {decisions.map((d) => (
            <tr key={d.id}>
              <td className={`${td} whitespace-nowrap`}>{formatDateTime(d.at)}</td>
              <td className={td}>
                <Mono>{d.tool ?? "—"}</Mono>
                {d.harness ? <p className="text-xs text-fg-muted">{harnessLabel(d.harness)}</p> : null}
              </td>
              <td className={td}>
                <Badge tone={d.decision === "deny" ? "err" : "warn"}>{d.decision}</Badge>
              </td>
              <td className={td}>
                <DecisionReason decision={d} />
              </td>
            </tr>
          ))}
        </tbody>
      </TableFrame>
      <p className="mt-3 text-sm">
        <Link href={MY_DECISIONS_HREF} className="underline underline-offset-2 hover:text-accent">
          All my decisions, and asking for an exception
        </Link>
      </p>
    </>
  );
}

/**
 * Why a decision was taken, in words, the policy's own reason as the harness showed it (TEMPA-259, when the CLI
 * logged it), and the policy ids it came from.
 */
export function DecisionReason({ decision }: { decision: MyDecision }) {
  return (
    <>
      {decision.reason ? <p className="text-sm text-fg">{decision.reason}</p> : null}
      {decision.policy_reason ? (
        <p className="break-words text-xs text-fg-muted">&ldquo;{decision.policy_reason}&rdquo;</p>
      ) : null}
      <p className="break-all text-xs text-fg-muted">
        <Mono>{decision.policy_ids.join(", ") || "—"}</Mono>
      </p>
    </>
  );
}
