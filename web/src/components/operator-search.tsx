import Link from "next/link";
import type { OperatorSearch } from "@/lib/api-types";
import { formatDateTime } from "@/lib/format";
import { tenantPagePath } from "@/lib/operator";
import { StatusBadge } from "./operator-tables";
import { Badge, Card, EmptyState, Mono, TableFrame, td, th } from "./ui";

const link = "font-medium text-fg underline-offset-2 hover:underline";

function TenantLink({ id, name }: { id: string; name: string }) {
  return (
    <>
      <Link href={tenantPagePath(id)} className={link}>
        {name}
      </Link>
      <Mono className="block text-fg-muted">{id}</Mono>
    </>
  );
}

/**
 * The operators' search results (TEMPA-282): tenants, people and devices, each linking to its tenant's page
 * in the operator console. Presentational; the page loads them on the server.
 */
export function OperatorSearchResults({ found }: { found: OperatorSearch }) {
  const none = !found.tenants.length && !found.people.length && !found.devices.length;
  if (none) {
    return (
      <EmptyState title={`Nothing found for "${found.query}"`}>
        Search for part of a tenant&apos;s id or name, a person&apos;s e-mail address, or a device&apos;s name
        or the start of its id.
      </EmptyState>
    );
  }
  return (
    <div className="grid gap-4">
      {found.truncated ? (
        <p role="status" className="text-sm text-fg-muted">
          More than {found.limit} results of one kind: only the first {found.limit} are shown. Search for more
          of the name or address.
        </p>
      ) : null}
      {found.tenants.length ? (
        <Card title="Tenants">
          <TableFrame label="Tenants found">
            <thead>
              <tr>
                <th className={th}>Tenant</th>
                <th className={th}>Status</th>
              </tr>
            </thead>
            <tbody>
              {found.tenants.map((t) => (
                <tr key={t.id}>
                  <td className={td}>
                    <TenantLink id={t.id} name={t.name} />
                  </td>
                  <td className={td}>
                    <StatusBadge tenant={{ status: t.status, status_reason: null }} />
                  </td>
                </tr>
              ))}
            </tbody>
          </TableFrame>
        </Card>
      ) : null}
      {found.people.length ? (
        <Card title="People">
          <TableFrame label="People found">
            <thead>
              <tr>
                <th className={th}>E-mail</th>
                <th className={th}>Name</th>
                <th className={th}>Tenant</th>
              </tr>
            </thead>
            <tbody>
              {found.people.map((p) => (
                <tr key={p.user_id}>
                  <td className={td}>{p.email}</td>
                  <td className={td}>{p.name ?? "—"}</td>
                  <td className={td}>
                    <TenantLink id={p.tenant} name={p.tenant_name} />
                  </td>
                </tr>
              ))}
            </tbody>
          </TableFrame>
        </Card>
      ) : null}
      {found.devices.length ? (
        <Card title="Devices">
          <TableFrame label="Devices found">
            <thead>
              <tr>
                <th className={th}>Device</th>
                <th className={th}>Owner</th>
                <th className={th}>Last seen</th>
                <th className={th}>Tenant</th>
              </tr>
            </thead>
            <tbody>
              {found.devices.map((d) => (
                <tr key={d.id}>
                  <td className={td}>
                    {d.name ?? "unnamed"} {d.revoked ? <Badge tone="warn">revoked</Badge> : null}
                    <Mono className="block text-fg-muted">{d.id}</Mono>
                  </td>
                  <td className={td}>{d.owner}</td>
                  <td className={td}>{d.last_seen_at ? formatDateTime(d.last_seen_at) : "never"}</td>
                  <td className={td}>
                    <TenantLink id={d.tenant} name={d.tenant_name} />
                  </td>
                </tr>
              ))}
            </tbody>
          </TableFrame>
        </Card>
      ) : null}
    </div>
  );
}
