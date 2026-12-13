/** The operator console's tables and blocks (TEMPA-057): presentational, the actions come in as callbacks. */
import Link from "next/link";
import type { ReactNode } from "react";
import type { AuditEntry, FleetSummary, OperatorTenant, TelemetryDeletion, TreeNode } from "@/lib/api-types";
import { formatDateTime } from "@/lib/format";
import {
  PAYER_LABELS,
  OWNER_LABELS,
  STATUS_LABELS,
  canDelete,
  exportPath,
  formatAge,
  relationLabel,
  refusedTotal,
  statusTone,
  syncLabel,
  tenantPagePath,
} from "@/lib/operator";
import { planRefLabel } from "@/lib/plan";
import { shortSha } from "@/lib/why";
import { ExportButton } from "./export-button";
import { Badge, EmptyState, Mono, TableFrame, dangerButtonClass, secondaryButtonClass, td, th } from "./ui";

export type TenantAction = "suspend" | "reactivate" | "delete";

const small = `${secondaryButtonClass} h-8 px-3 text-xs`;
const smallDanger = `${dangerButtonClass} h-8 px-3 text-xs`;

export function StatusBadge({ tenant }: { tenant: Pick<OperatorTenant, "status" | "status_reason"> }) {
  return (
    <Badge tone={statusTone(tenant.status)} title={tenant.status_reason ?? undefined}>
      {STATUS_LABELS[tenant.status]}
    </Badge>
  );
}

/** Suspend or reactivate, export (after a confirmation, a form post that downloads), and delete once suspended. */
export function TenantActionButtons({
  tenant,
  onAction,
}: {
  tenant: OperatorTenant;
  onAction: (action: TenantAction, tenant: OperatorTenant) => void;
}) {
  return (
    <div className="flex flex-wrap justify-end gap-2">
      {tenant.status === "active" && !tenant.home ? (
        <button
          type="button"
          className={small}
          onClick={() => onAction("suspend", tenant)}
          aria-label={`Suspend ${tenant.id}`}
        >
          Suspend
        </button>
      ) : null}
      {tenant.status === "suspended" ? (
        <button
          type="button"
          className={small}
          onClick={() => onAction("reactivate", tenant)}
          aria-label={`Reactivate ${tenant.id}`}
        >
          Reactivate
        </button>
      ) : null}
      {tenant.status !== "deleting" ? (
        <ExportButton action={exportPath(tenant.id)} subject={tenant.id} />
      ) : null}
      {canDelete(tenant) ? (
        <button
          type="button"
          className={smallDanger}
          onClick={() => onAction("delete", tenant)}
          aria-label={`Delete ${tenant.id}`}
        >
          Delete
        </button>
      ) : null}
    </div>
  );
}

export function TenantsTable({
  tenants,
  onAction,
  filtered = false,
}: {
  tenants: OperatorTenant[];
  onAction: (action: TenantAction, tenant: OperatorTenant) => void;
  /** A search or filter is on: an empty list means nothing matches, not that there are no tenants. */
  filtered?: boolean;
}) {
  if (!tenants.length) {
    return filtered ? (
      <EmptyState title="No tenants match">Change the search or the filters.</EmptyState>
    ) : (
      <EmptyState title="No tenants yet" />
    );
  }
  return (
    <TableFrame label="Tenants">
      <thead>
        <tr>
          <th className={th}>Tenant</th>
          <th className={th}>Status</th>
          <th className={th}>Plan</th>
          <th className={th}>Partner</th>
          <th className={th}>Paid by</th>
          <th className={th}>
            <abbr title="Whether the tenant has a platform owner of its own" className="no-underline">
              Owner
            </abbr>
          </th>
          <th className={`${th} text-right`}>Users</th>
          <th className={`${th} text-right`}>
            <abbr title="Devices with a heartbeat in the last 30 days" className="no-underline">
              Active devices
            </abbr>
          </th>
          <th className={`${th} text-right`}>Nodes</th>
          <th className={th}>Live config</th>
          <th className={`${th} text-right`}>
            <abbr title="Rate limit refusals since this replica started" className="no-underline">
              429s
            </abbr>
          </th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {tenants.map((t) => (
          <tr key={t.id}>
            <td className={td}>
              <Link
                href={`/operator/tenants/${encodeURIComponent(t.id)}`}
                className="font-medium text-fg underline-offset-2 hover:underline"
              >
                {t.name}
              </Link>{" "}
              {t.home ? <Badge>home</Badge> : null}{" "}
              {relationLabel(t) ? <Badge>{relationLabel(t)}</Badge> : null}
              <Mono className="block text-fg-muted">{t.id}</Mono>
            </td>
            <td className={td}>
              <StatusBadge tenant={t} />
            </td>
            <td className={`${td} text-xs`}>{planRefLabel(t.plan)}</td>
            <td className={`${td} text-xs`}>
              {t.partner_id ? (
                <Link href={tenantPagePath(t.partner_id)} className="underline-offset-2 hover:underline">
                  <Mono>{t.partner_id}</Mono>
                </Link>
              ) : (
                <span className="text-fg-muted">—</span>
              )}
            </td>
            <td className={`${td} text-xs`}>{t.billed_to ? PAYER_LABELS[t.billed_to] : "—"}</td>
            <td className={td}>
              {t.owner ? (
                <Badge tone={t.owner === "joined" ? "ok" : t.owner === "expired" ? "warn" : "neutral"}>
                  {OWNER_LABELS[t.owner]}
                </Badge>
              ) : (
                <span className="text-fg-muted">—</span>
              )}
            </td>
            <td className={`${td} tempa-num text-right`}>{t.counts.users}</td>
            <td className={`${td} tempa-num text-right`}>{t.counts.devices_active_30d}</td>
            <td className={`${td} tempa-num text-right`}>{t.counts.nodes}</td>
            <td className={td}>
              {t.live_config ? (
                <>
                  <Mono>{shortSha(t.live_config.sha)}</Mono>{" "}
                  <span className="text-xs text-fg-muted">{formatAge(t.live_config.age_seconds)}</span>
                </>
              ) : (
                <span className="text-fg-muted">none</span>
              )}
              {t.latest_config && t.latest_config.status === "invalid" ? (
                <Badge tone="err" title={`${t.latest_config.errors} validation errors`}>
                  newest invalid
                </Badge>
              ) : null}
            </td>
            <td className={`${td} tempa-num text-right`}>{refusedTotal(t.rate_limits)}</td>
            <td className={td}>
              <TenantActionButtons tenant={t} onAction={onAction} />
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

export function TelemetryDeletionsTable({ deletions }: { deletions: TelemetryDeletion[] }) {
  if (!deletions.length) return <EmptyState title="Nothing pending" />;
  return (
    <TableFrame label="Pending telemetry deletions">
      <thead>
        <tr>
          <th className={th}>Tenant</th>
          <th className={th}>Requested</th>
          <th className={`${th} text-right`}>Attempts</th>
          <th className={th}>Last error</th>
        </tr>
      </thead>
      <tbody>
        {deletions.map((d) => (
          <tr key={d.id}>
            <td className={td}>
              <Mono>{d.tenant}</Mono>
            </td>
            <td className={td}>
              {formatDateTime(d.requested_at)}
              <span className="block text-xs text-fg-muted">{d.requested_by}</span>
            </td>
            <td className={`${td} tempa-num text-right`}>{d.attempts}</td>
            <td className={`${td} break-words text-xs text-fg-muted`}>{d.last_error ?? "—"}</td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

export function TenantFacts({ tenant }: { tenant: OperatorTenant }) {
  const rows: [string, ReactNode][] = [
    ["Status", <StatusBadge key="s" tenant={tenant} />],
    ["Suspension note (operators only)", tenant.status_reason ?? "—"],
    ["Created", formatDateTime(tenant.created_at)],
    ["Users", tenant.counts.users],
    ["Devices active in 30 days", tenant.counts.devices_active_30d],
    ["Nodes", tenant.counts.nodes],
    [
      "Live config",
      tenant.live_config
        ? `${shortSha(tenant.live_config.sha)}, published ${formatAge(tenant.live_config.age_seconds)} ago`
        : "none",
    ],
    [
      "Newest config version",
      tenant.latest_config
        ? `${shortSha(tenant.latest_config.sha)} ${tenant.latest_config.status}${
            tenant.latest_config.errors ? `, ${tenant.latest_config.errors} errors` : ""
          }`
        : "none",
    ],
    ["Config sync (this replica)", syncLabel(tenant.config_sync?.last_run)],
    ["Last sync error", tenant.config_sync?.last_error?.error ?? "—"],
    ["Plan", planRefLabel(tenant.plan)],
    ["Partner relationship", relationLabel(tenant) ?? "none"],
    [
      "Suspended by",
      tenant.status === "suspended"
        ? tenant.suspended_by === "partner"
          ? "its partner"
          : "an operator"
        : "—",
    ],
  ];
  return (
    <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-fg-muted">{label}</dt>
          <dd className="min-w-0 break-words text-fg">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function FleetFacts({ fleet }: { fleet: FleetSummary }) {
  const versions = Object.entries(fleet.cli_versions);
  return (
    <div className="text-sm">
      <p>
        <span className="tempa-num font-medium">{fleet.devices}</span> devices,{" "}
        <span className="tempa-num font-medium">{fleet.active_30d}</span> active in 30 days,{" "}
        <span className="tempa-num font-medium">{fleet.stale}</span> stale,{" "}
        <span className="tempa-num font-medium">{fleet.revoked}</span> revoked.
      </p>
      <p className="mt-2 text-xs text-fg-muted">
        CLI versions (latest {fleet.latest_cli_version}):{" "}
        {versions.length ? versions.map(([v, n]) => `${v} × ${n}`).join(", ") : "none"}
      </p>
    </div>
  );
}

export function SupportTree({
  nodes,
  onProfile,
}: {
  nodes: TreeNode[];
  onProfile: (node: TreeNode) => void;
}) {
  if (!nodes.length) return <EmptyState title="No nodes" />;
  return (
    <ul className="flex flex-col gap-1" aria-label="Tree">
      {nodes.map((n) => (
        <li
          key={n.id}
          className="flex flex-wrap items-center justify-between gap-2"
          style={{ paddingLeft: `${(n.path.split(".").length - 1) * 1}rem` }}
        >
          <span className="min-w-0">
            <span className="text-fg">{n.name}</span> <Mono className="text-fg-muted">{n.id}</Mono>{" "}
            <span className="text-xs text-fg-subtle">{n.kind}</span>
          </span>
          <button
            type="button"
            className={small}
            onClick={() => onProfile(n)}
            aria-label={`Effective profile of ${n.id}`}
          >
            Profile
          </button>
        </li>
      ))}
    </ul>
  );
}

export function SupportAudit({ entries }: { entries: AuditEntry[] }) {
  if (!entries.length) return <EmptyState title="No audit entries" />;
  return (
    <TableFrame label="Recent audit entries">
      <thead>
        <tr>
          <th className={th}>When</th>
          <th className={th}>Who</th>
          <th className={th}>What</th>
          <th className={th}>Target</th>
        </tr>
      </thead>
      <tbody>
        {entries.map((e) => (
          <tr key={e.id}>
            <td className={`${td} whitespace-nowrap`}>{formatDateTime(e.at)}</td>
            <td className={`${td} break-all`}>{e.actor}</td>
            <td className={td}>
              <Mono>{e.action}</Mono>
            </td>
            <td className={`${td} break-all text-fg-muted`}>{e.target ?? "—"}</td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}
