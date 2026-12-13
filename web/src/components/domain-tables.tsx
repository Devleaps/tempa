/** Verified domains and join requests (TEMPA-065): presentational tables, the actions come in as callbacks. */
import type { JoinRequest, TenantDomain } from "@/lib/api-types";
import { POLICY_LABELS, STATUS_LABELS, STATUS_TONE, joinSummary } from "@/lib/domains";
import { formatDate, formatDateTime } from "@/lib/format";
import { roleLabel } from "@/lib/people";
import { Badge, EmptyState, Mono, TableFrame, dangerButtonClass, secondaryButtonClass, td, th } from "./ui";

const small = `${secondaryButtonClass} h-8 px-3 text-xs`;
const smallDanger = `${dangerButtonClass} h-8 px-3 text-xs`;

export function DomainsTable({
  domains,
  busy,
  onVerify,
  onSettings,
  onRemove,
}: {
  domains: TenantDomain[];
  busy: string | null;
  onVerify: (domain: TenantDomain) => void;
  onSettings: (domain: TenantDomain) => void;
  onRemove: (domain: TenantDomain) => void;
}) {
  if (!domains.length) {
    return (
      <EmptyState title="No domains yet">
        Add your company&apos;s e-mail domain, publish its TXT record and verify it; then people who sign in
        with an address there can join this tenant.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="Domains">
      <thead>
        <tr>
          <th className={th}>Domain</th>
          <th className={th}>DNS record</th>
          <th className={th}>Joining</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {domains.map((d) => (
          <tr key={d.domain}>
            <td className={`${td} break-all`}>
              <Mono className="text-fg">{d.domain}</Mono>
              <div className="mt-1">
                <Badge tone={STATUS_TONE[d.status]} title={d.check_error ?? undefined}>
                  {STATUS_LABELS[d.status]}
                </Badge>
              </div>
              <p className="mt-1 text-xs text-fg-muted">
                {d.status === "verified" && d.verified_at
                  ? `Found ${formatDateTime(d.verified_at)}`
                  : d.checked_at
                    ? `Checked ${formatDateTime(d.checked_at)}`
                    : `Added ${formatDate(d.created_at)}`}
              </p>
            </td>
            <td className={`${td} min-w-56`}>
              <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-xs">
                <dt className="text-fg-muted">Type</dt>
                <dd>
                  <Mono>{d.record.type}</Mono>
                </dd>
                <dt className="text-fg-muted">Name</dt>
                <dd className="break-all">
                  <Mono>{d.record.name}</Mono>
                </dd>
                <dt className="text-fg-muted">Value</dt>
                <dd className="break-all">
                  <Mono>{d.record.value}</Mono>
                </dd>
              </dl>
              {d.check_error && d.status !== "verified" ? (
                <p className="mt-1 text-xs text-err">{d.check_error}</p>
              ) : null}
            </td>
            <td className={td}>
              <p className="text-sm text-fg">{POLICY_LABELS[d.join_policy]}</p>
              <p className="text-xs text-fg-muted">{joinSummary(d)}</p>
            </td>
            <td className={`${td} text-right`}>
              <div className="flex flex-wrap justify-end gap-1">
                <button
                  type="button"
                  className={small}
                  disabled={busy === d.domain}
                  onClick={() => onVerify(d)}
                  aria-label={`Verify ${d.domain} now`}
                >
                  {busy === d.domain ? "Checking…" : "Verify now"}
                </button>
                <button
                  type="button"
                  className={small}
                  onClick={() => onSettings(d)}
                  aria-label={`Joining through ${d.domain}`}
                >
                  Joining
                </button>
                <button
                  type="button"
                  className={smallDanger}
                  onClick={() => onRemove(d)}
                  aria-label={`Remove ${d.domain}`}
                >
                  Remove
                </button>
              </div>
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

export function JoinRequestsTable({
  requests,
  busy,
  onApprove,
  onDeny,
}: {
  requests: JoinRequest[];
  busy: boolean;
  onApprove: (request: JoinRequest) => void;
  onDeny: (request: JoinRequest) => void;
}) {
  if (!requests.length) return <EmptyState title="No pending join requests" />;
  return (
    <TableFrame label="Join requests">
      <thead>
        <tr>
          <th className={th}>E-mail</th>
          <th className={th}>Joins</th>
          <th className={th}>Asked</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {requests.map((r) => (
          <tr key={r.id}>
            <td className={`${td} break-all`}>
              <Mono>{r.email}</Mono>
              {r.domain ? <p className="text-xs text-fg-muted">verified address at {r.domain}</p> : null}
            </td>
            <td className={td}>
              {roleLabel(r.role)} on <Mono>{r.node}</Mono>
            </td>
            <td className={`${td} whitespace-nowrap text-fg-muted`}>{formatDateTime(r.created_at)}</td>
            <td className={`${td} text-right`}>
              <div className="flex flex-wrap justify-end gap-1">
                <button
                  type="button"
                  className={small}
                  disabled={busy}
                  onClick={() => onApprove(r)}
                  aria-label={`Approve ${r.email}`}
                >
                  Approve
                </button>
                <button
                  type="button"
                  className={smallDanger}
                  disabled={busy}
                  onClick={() => onDeny(r)}
                  aria-label={`Deny ${r.email}`}
                >
                  Deny
                </button>
              </div>
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}
