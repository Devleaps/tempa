import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { AutoRefresh } from "@/components/auto-refresh";
import { NotOperator, OperatorNav } from "@/components/operator-nav";
import { Badge, Card, Mono, PageHeader, TableFrame, td, th } from "@/components/ui";
import { formatDateTime } from "@/lib/format";
import { healthChecks, syncLabel } from "@/lib/operator";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Health · Operator console" };

const TONE_LABEL = { ok: "OK", warn: "Attention", err: "Problem", neutral: "Info" } as const;

/** The installation's health for operators (TEMPA-057). */
export default async function OperatorHealthPage() {
  const me = await getViewer();
  if (!me) return null;
  const header = (
    <PageHeader
      eyebrow="Operator console"
      title="Installation health"
      description="What to check first when something is off. Config sync and rate limit refusals are this replica's: with several replicas, each knows its own."
    />
  );
  if (!me.operator) {
    return (
      <>
        {header}
        <NotOperator reason={me.operator_refused} />
      </>
    );
  }
  const health = await load((api) => api.installationHealth());
  return (
    <>
      {header}
      <OperatorNav installation={me} current="/operator/health" />
      {"error" in health ? (
        <ApiErrorState error={health.error} what="the installation's health" />
      ) : (
        <>
          <AutoRefresh seconds={60} />
          <Card title="Checks" className="mb-4">
            <ul className="flex flex-col divide-y divide-line">
              {healthChecks(health.data).map((check) => (
                <li key={check.label} className="flex flex-wrap items-start justify-between gap-2 py-2">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-fg">{check.label}</p>
                    {check.note ? <p className="text-xs text-fg-muted">{check.note}</p> : null}
                  </div>
                  <div className="flex items-center gap-2">
                    <Mono className="text-fg">{check.value}</Mono>
                    <Badge tone={check.tone === "neutral" ? "neutral" : check.tone}>
                      {TONE_LABEL[check.tone]}
                    </Badge>
                  </div>
                </li>
              ))}
            </ul>
          </Card>
          <Card
            title="Config sync per tenant"
            description={`As replica ${health.data.config_sync.replica} saw it since it started.`}
          >
            {health.data.config_sync.tenants.length ? (
              <TableFrame label="Config sync per tenant">
                <thead>
                  <tr>
                    <th className={th}>Tenant</th>
                    <th className={th}>Config repo</th>
                    <th className={th}>Last run</th>
                    <th className={th}>Last error</th>
                  </tr>
                </thead>
                <tbody>
                  {health.data.config_sync.tenants.map((t) => (
                    <tr key={t.tenant}>
                      <td className={td}>
                        <Mono>{t.tenant}</Mono>
                      </td>
                      <td className={`${td} break-all`}>
                        {t.repo ?? "—"}
                        {t.interval_seconds !== null ? (
                          <span className="block text-xs text-fg-muted">every {t.interval_seconds} s</span>
                        ) : null}
                      </td>
                      <td className={td}>
                        {syncLabel(t.last_run)}
                        <span className="block text-xs text-fg-muted">
                          {t.last_run ? formatDateTime(t.last_run.at) : ""}
                        </span>
                      </td>
                      <td className={`${td} break-words text-xs text-fg-muted`}>
                        {t.last_error ? `${formatDateTime(t.last_error.at)}: ${t.last_error.error}` : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </TableFrame>
            ) : (
              <p className="text-sm text-fg-muted">No tenant has a config source this replica may sync.</p>
            )}
          </Card>
        </>
      )}
    </>
  );
}
