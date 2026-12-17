/** The People view's tables (TEMPA-064): presentational, the actions come in as callbacks. */
import type { Invitation, Member, Role } from "@/lib/api-types";
import { formatDate } from "@/lib/format";
import { SOURCE_HELP, SOURCE_LABELS, personLabel, revocableRoles, roleLabel } from "@/lib/people";
import { Badge, EmptyState, Mono, TableFrame, secondaryButtonClass, td, th } from "./ui";

const small = `${secondaryButtonClass} h-8 px-3 text-xs`;

/** Without `onDetails` (a team's hub) the table only reads: no action per person. */
export function MembersTable({
  members,
  assignable,
  onDetails,
}: {
  members: Member[];
  assignable: readonly Role[];
  onDetails?: (member: Member) => void;
}) {
  if (!members.length) {
    return (
      <EmptyState title="Nobody has a role on this node itself">
        Roles on a parent node apply here too; invite someone to give them a role on this node.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="Members">
      <thead>
        <tr>
          <th className={th}>Person</th>
          <th className={th}>Roles</th>
          {onDetails ? (
            <th className={th}>
              <span className="sr-only">Actions</span>
            </th>
          ) : null}
        </tr>
      </thead>
      <tbody>
        {members.map((m) => (
          <tr key={m.user_id}>
            <td className={`${td} break-all`}>
              {m.name && m.name !== m.email ? <span className="block text-fg">{m.name}</span> : null}
              <Mono className="text-fg-muted">{m.email}</Mono>
            </td>
            <td className={td}>
              <ul className="flex flex-wrap gap-1" aria-label={`Roles of ${m.email}`}>
                {m.roles.map((r) => (
                  <li key={`${r.role}:${r.source}`}>
                    <Badge tone={r.source === "manual" ? "ok" : "neutral"} title={SOURCE_HELP[r.source]}>
                      {roleLabel(r.role)} · {SOURCE_LABELS[r.source]}
                    </Badge>
                  </li>
                ))}
              </ul>
            </td>
            {onDetails ? (
              <td className={`${td} text-right`}>
                <button
                  type="button"
                  className={small}
                  onClick={() => onDetails(m)}
                  aria-label={`Details of ${personLabel(m)}`}
                >
                  {revocableRoles(m, assignable).length ? "Manage" : "Details"}
                </button>
              </td>
            ) : null}
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

export function InvitationsTable({
  invitations,
  assignable,
  onRevoke,
}: {
  invitations: Invitation[];
  assignable: readonly Role[];
  onRevoke: (invitation: Invitation) => void;
}) {
  if (!invitations.length) return <EmptyState title="No pending invites" />;
  return (
    <TableFrame label="Pending invites">
      <thead>
        <tr>
          <th className={th}>E-mail</th>
          <th className={th}>Role</th>
          <th className={th}>Invited by</th>
          <th className={th}>Expires</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {invitations.map((i) => (
          <tr key={i.id}>
            <td className={`${td} break-all`}>
              <Mono>{i.email}</Mono>
            </td>
            <td className={td}>{roleLabel(i.role)}</td>
            <td className={`${td} break-all text-fg-muted`}>{i.invited_by}</td>
            <td className={`${td} whitespace-nowrap text-fg-muted`}>{formatDate(i.expires_at)}</td>
            <td className={`${td} text-right`}>
              {assignable.includes(i.role) ? (
                <button
                  type="button"
                  className={small}
                  onClick={() => onRevoke(i)}
                  aria-label={`Withdraw the invite for ${i.email}`}
                >
                  Withdraw
                </button>
              ) : null}
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}
