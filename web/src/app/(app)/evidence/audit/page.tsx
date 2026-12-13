import { ChevronRight } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { NoAccess } from "@/components/no-access";
import { NodePicker } from "@/components/node-picker";
import {
  Badge,
  Card,
  EmptyState,
  Mono,
  PageHeader,
  TableFrame,
  buttonClass,
  cn,
  inputClass,
  secondaryButtonClass,
  td,
  th,
} from "@/components/ui";
import type { AuditEntry, AuditRangeCheck } from "@/lib/api-types";
import {
  AUDIT_ACTION_GROUPS,
  AUDIT_EXPORT_ROWS,
  actionLabel,
  auditEntriesHref,
  auditExportHref,
  auditHref,
  auditQuery,
  chainStatus,
  detailFields,
  hasFilters,
  parseAuditFilters,
} from "@/lib/audit";
import type { AuditFilters } from "@/lib/audit";
import { formatDateTime, formatNumber } from "@/lib/format";
import { EVIDENCE_HREF, evidenceReader } from "@/lib/nav";
import { hasPermission, nodesWith, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { nodeIdOf } from "@/lib/why";
import { presets } from "@/lib/work";

export const metadata: Metadata = { title: "Audit log" };

const label = "mb-1 block text-xs font-medium text-fg-muted";
const chip = "rounded-full border px-3 py-1 text-xs";
const filterLink = "break-all font-mono text-[12.5px] hover:underline";

export default async function AuditPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "audit.read")) {
    return <NoAccess section="The audit log" roles={rolesWith("audit.read")} />;
  }
  const filters = parseAuditFilters(await searchParams);
  const [page, nodes, actors] = await Promise.all([
    load((api) => api.audit(auditQuery(filters))),
    load((api) => api.nodes()),
    load((api) => api.auditActors()),
  ]);
  const nodeOptions = "data" in nodes ? nodesWith(nodes.data.nodes, me.roles, "audit.read") : [];
  const shown = "data" in page ? page.data.entries : [];
  const chain = shown.length
    ? await load((api) => api.verifyAuditRange(shown[shown.length - 1]!.id, shown[0]!.id))
    : null;

  return (
    <>
      <PageHeader
        eyebrow="Evidence"
        title="Audit log"
        description="Every change and every sign-in, newest first. The log is append-only and hash-chained; you see the entries inside your part of the tree."
        actions={
          evidenceReader(me.roles) ? (
            <Link href={EVIDENCE_HREF} className={secondaryButtonClass}>
              Evidence report
            </Link>
          ) : null
        }
      />

      <Card title="Filters" className="mb-4">
        <form action="/evidence/audit" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-6">
          <ActionFilter selected={filters.actions} />
          <div className="lg:col-span-2">
            <label htmlFor="f-actor" className={label}>
              Actor
            </label>
            <input
              id="f-actor"
              name="actor"
              list="audit-actors"
              defaultValue={filters.actor}
              placeholder="name@example.com"
              autoComplete="off"
              className={inputClass}
            />
            {"data" in actors ? (
              <datalist id="audit-actors">
                {actors.data.actors.map((a) => (
                  <option key={a} value={a} />
                ))}
              </datalist>
            ) : null}
          </div>
          <div className="lg:col-span-2">
            <label htmlFor="f-node" className={label}>
              Node (and below)
            </label>
            <NodePicker
              id="f-node"
              name="node"
              nodes={nodeOptions}
              defaultValue={filters.node}
              emptyOption={{ label: "All of my scope" }}
            />
          </div>
          <div className="lg:col-span-2">
            <label htmlFor="f-target" className={label}>
              Target
            </label>
            <input
              id="f-target"
              name="target"
              defaultValue={filters.target}
              placeholder="e.g. skill:tdd-workflow or a sha"
              className={inputClass}
            />
          </div>
          <div>
            <label htmlFor="f-from" className={label}>
              From
            </label>
            <input id="f-from" name="from" type="date" defaultValue={filters.from} className={inputClass} />
          </div>
          <div>
            <label htmlFor="f-to" className={label}>
              To (inclusive)
            </label>
            <input id="f-to" name="to" type="date" defaultValue={filters.to} className={inputClass} />
          </div>
          <div className="flex items-end gap-2 lg:col-span-2">
            <button type="submit" className={buttonClass}>
              Apply
            </button>
            {hasFilters(filters) ? (
              <Link href="/evidence/audit" className={secondaryButtonClass}>
                Clear
              </Link>
            ) : null}
          </div>
        </form>
        <DatePresets filters={filters} />
      </Card>

      <ExportCard filters={filters} chainExport={hasPermission(me.roles, "tenant.export")} />

      {"error" in page ? (
        <ApiErrorState error={page.error} what="these audit entries" />
      ) : (
        <Card
          title={filters.before ? "Older entries" : "Latest entries"}
          description={`${formatNumber(shown.length)} shown of ${formatNumber(page.data.total)} ${
            page.data.total === 1 ? "entry" : "entries"
          } that match`}
          actions={chain && "data" in chain ? <ChainBadge check={chain.data} /> : null}
        >
          {shown.length ? (
            <EntryTable entries={shown} filters={filters} />
          ) : (
            <EmptyState title="No entries">
              {hasFilters(filters)
                ? "Nothing matches these filters."
                : "Nothing has been logged in your scope yet."}
            </EmptyState>
          )}
          <nav aria-label="Audit pages" className="mt-4 flex items-center justify-between gap-2">
            {filters.before ? (
              <Link href={auditHref(filters, null)} className={secondaryButtonClass}>
                Newest
              </Link>
            ) : (
              <span />
            )}
            {page.data.next_before ? (
              <Link href={auditHref(filters, page.data.next_before)} className={secondaryButtonClass}>
                Older entries
              </Link>
            ) : null}
          </nav>
        </Card>
      )}
    </>
  );
}

/** Actions grouped by area, any number of them; the summary says how many are chosen. */
function ActionFilter({ selected }: { selected: string[] }) {
  const chosen = new Set(selected);
  return (
    <details className="sm:col-span-2 lg:col-span-6" open={selected.length > 0}>
      <summary className="flex cursor-pointer items-center gap-1 text-xs font-medium text-fg-muted hover:text-fg">
        <ChevronRight className="tempa-chevron size-3.5 transition-transform" aria-hidden />
        Actions: {selected.length ? `${selected.length} chosen` : "any"}
      </summary>
      <div className="mt-2 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {AUDIT_ACTION_GROUPS.map((group) => (
          <fieldset key={group.id} className="rounded-md border border-line p-3">
            <legend className="px-1 text-xs font-semibold text-fg">{group.label}</legend>
            <ul className="space-y-1">
              {group.actions.map((a) => (
                <li key={a.action}>
                  <label className="flex items-start gap-2 text-sm" title={a.action}>
                    <input
                      type="checkbox"
                      name="action"
                      value={a.action}
                      defaultChecked={chosen.has(a.action)}
                      className="mt-1"
                    />
                    <span>{a.label}</span>
                  </label>
                </li>
              ))}
            </ul>
          </fieldset>
        ))}
      </div>
    </details>
  );
}

/** Quick date ranges, as on the work board; the other filters stay. */
function DatePresets({ filters }: { filters: AuditFilters }) {
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2" aria-label="Date presets">
      {presets(new Date()).map((p) => {
        const active = p.from === filters.from && p.to === filters.to;
        return (
          <Link
            key={p.id}
            href={auditHref({ ...filters, from: p.from, to: p.to }, null)}
            aria-current={active ? "true" : undefined}
            className={cn(
              chip,
              active
                ? "border-accent bg-accent text-on-accent"
                : "border-line-strong text-fg-muted hover:text-fg",
            )}
          >
            {p.label}
          </Link>
        );
      })}
    </div>
  );
}

function ExportCard({ filters, chainExport }: { filters: AuditFilters; chainExport: boolean }) {
  return (
    <Card
      title="Export"
      className="mb-4"
      description="The entries that match the filters, in your part of the tree, oldest first, with their hashes. Each download is recorded in this log."
    >
      <div className="flex flex-wrap gap-2">
        <a href={auditEntriesHref(filters, "csv")} className={secondaryButtonClass} download>
          Download CSV
        </a>
        <a href={auditEntriesHref(filters, "json")} className={secondaryButtonClass} download>
          Download JSON
        </a>
      </div>
      {chainExport ? (
        <div className="mt-4 border-t border-line pt-4">
          <p className="mb-2 text-xs text-fg-muted">
            {`The whole tenant's chain (not limited by the node), at most ${AUDIT_EXPORT_ROWS.toLocaleString("en")} entries per file: check a file offline with tempa audit verify.`}
          </p>
          <div className="flex flex-wrap gap-2">
            <a href={auditExportHref(filters, "jsonl")} className={secondaryButtonClass} download>
              Chain as JSONL
            </a>
            <a href={auditExportHref(filters, "csv")} className={secondaryButtonClass} download>
              Chain as CSV
            </a>
          </div>
        </div>
      ) : null}
    </Card>
  );
}

function ChainBadge({ check }: { check: AuditRangeCheck }) {
  const status = chainStatus(check);
  return (
    <Badge tone={status.ok ? "ok" : "err"} title="The hash chain recomputed for the entries shown">
      {status.text}
    </Badge>
  );
}

function EntryTable({ entries, filters }: { entries: AuditEntry[]; filters: AuditFilters }) {
  return (
    <TableFrame label="Audit entries">
      <thead>
        <tr>
          <th className={th}>When</th>
          <th className={th}>Action</th>
          <th className={th}>Actor</th>
          <th className={th}>Target</th>
          <th className={th}>Node</th>
          <th className={th}>Details</th>
        </tr>
      </thead>
      <tbody>
        {entries.map((e) => (
          <tr key={e.id}>
            <td className={`${td} whitespace-nowrap text-fg-muted`}>
              <time dateTime={e.at}>{formatDateTime(e.at)}</time>
            </td>
            <td className={td}>
              <span className="block text-sm">{actionLabel(e.action)}</span>
              <Mono className="text-fg-subtle">{e.action}</Mono>
            </td>
            <td className={td}>
              <Link
                href={auditHref({ ...filters, actor: e.actor }, null)}
                className={filterLink}
                title="Only this actor"
              >
                {e.actor}
              </Link>
              {e.channel ? (
                <span className="ml-1">
                  <Badge>{e.channel}</Badge>
                </span>
              ) : null}
            </td>
            <td className={td}>
              {e.target ? (
                <Link
                  href={auditHref({ ...filters, target: e.target }, null)}
                  className={filterLink}
                  title="Only this target"
                >
                  {e.target}
                </Link>
              ) : (
                <span className="text-fg-subtle">—</span>
              )}
            </td>
            <td className={td}>
              {e.node ? (
                <Link
                  href={auditHref({ ...filters, node: nodeIdOf(e.node) }, null)}
                  className={filterLink}
                  title={`Only ${e.node} and below`}
                >
                  {nodeIdOf(e.node)}
                </Link>
              ) : (
                <span className="text-xs text-fg-subtle">tenant-wide</span>
              )}
            </td>
            <td className={td}>
              <EntryDetails entry={e} />
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

/** The details as labelled fields, the raw JSON and the hash behind a disclosure. */
function EntryDetails({ entry }: { entry: AuditEntry }) {
  const fields = detailFields(entry.action, entry.details);
  return (
    <div className="max-w-sm">
      {fields.length ? (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
          {fields.map((f) => (
            <div key={f.key} className="contents">
              <dt className="text-fg-muted">{f.label}</dt>
              <dd className="break-all text-fg">{f.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      <details className="mt-1">
        <summary className="flex items-center gap-1 text-xs text-fg-muted hover:text-fg">
          <ChevronRight className="tempa-chevron size-3.5 transition-transform" aria-hidden />#{entry.id} raw
          <span className="sr-only"> details as JSON</span>
        </summary>
        <pre className="tempa-pre mt-1 text-fg">{JSON.stringify(entry.details, null, 2)}</pre>
        <p
          className="mt-1 break-all font-mono text-[11px] text-fg-subtle"
          title="Hash chained to the previous entry"
        >
          hash {entry.hash}
        </p>
      </details>
    </div>
  );
}
