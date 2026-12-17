import type { Metadata } from "next";
import { TempaLockup } from "@/components/brand";
import { Badge } from "@/components/ui";
import { createApiClient } from "@/lib/api";
import type { PublicIncident, PublicStatus } from "@/lib/api-types";
import { apiUrl } from "@/lib/env";
import { formatDateTime } from "@/lib/format";
import {
  COMPONENT_LABELS,
  HEADLINES,
  INCIDENT_STATUS_LABELS,
  SEVERITY_LABELS,
  componentTone,
  splitIncidents,
  unreachable,
} from "@/lib/status";

export const metadata: Metadata = { title: "Status" };
export const dynamic = "force-dynamic";

/** The status as tempa-api tells it (cached there for 15 seconds); an outage when it cannot be reached. */
async function currentStatus(): Promise<PublicStatus> {
  try {
    return await createApiClient({ baseUrl: apiUrl() }).publicStatus();
  } catch {
    return unreachable(new Date());
  }
}

/**
 * The public status page (TEMPA-131): no sign-in. Each component's status comes from tempa-api's `/readyz`
 * checks and the incidents the operators post; the incidents show what operators wrote for customers.
 */
export default async function StatusPage() {
  const status = await currentStatus();
  const { open, resolved } = splitIncidents(status.incidents);
  return (
    <main className="mx-auto w-full max-w-3xl px-4 py-10">
      <header className="mb-8 flex flex-wrap items-center justify-between gap-3">
        <TempaLockup className="h-6 text-fg" />
        <p className="text-xs text-fg-muted">Updated {formatDateTime(status.updated_at)}</p>
      </header>
      <section
        aria-labelledby="overall"
        className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line bg-bg-elev px-5 py-4"
      >
        <h1 id="overall" className="font-display text-xl font-semibold text-fg">
          {HEADLINES[status.status]}
        </h1>
        <Badge tone={componentTone(status.status)}>{COMPONENT_LABELS[status.status]}</Badge>
      </section>

      {open.length ? (
        <section aria-labelledby="open" className="mb-6">
          <h2 id="open" className="mb-3 font-display text-base font-semibold text-fg">
            Current incidents
          </h2>
          <div className="flex flex-col gap-3">
            {open.map((incident) => (
              <IncidentCard key={incident.id} incident={incident} />
            ))}
          </div>
        </section>
      ) : null}

      <section aria-labelledby="components" className="mb-6">
        <h2 id="components" className="mb-3 font-display text-base font-semibold text-fg">
          Components
        </h2>
        <ul className="divide-y divide-line rounded-lg border border-line bg-bg-elev">
          {status.components.map((component) => (
            <li key={component.id} className="flex flex-wrap items-center justify-between gap-2 px-5 py-3">
              <span className="text-sm text-fg">{component.name}</span>
              <Badge tone={componentTone(component.status)}>{COMPONENT_LABELS[component.status]}</Badge>
            </li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="past">
        <h2 id="past" className="mb-3 font-display text-base font-semibold text-fg">
          Resolved in the last week
        </h2>
        {resolved.length ? (
          <div className="flex flex-col gap-3">
            {resolved.map((incident) => (
              <IncidentCard key={incident.id} incident={incident} />
            ))}
          </div>
        ) : (
          <p className="text-sm text-fg-muted">No incidents.</p>
        )}
      </section>

      <p className="mt-10 text-xs text-fg-muted">
        Developers keep working while Tempa is unavailable: the CLI falls back to the last profile it synced.
        Questions: ask your organisation&apos;s Tempa admin or reply to an incident e-mail.
      </p>
    </main>
  );
}

function IncidentCard({ incident }: { incident: PublicIncident }) {
  return (
    <article className="rounded-lg border border-line bg-bg-elev px-5 py-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-medium text-fg">{incident.title}</h3>
        <span className="flex gap-2">
          <Badge>{SEVERITY_LABELS[incident.severity]}</Badge>
          <Badge tone={incident.status === "resolved" ? "ok" : "warn"}>
            {INCIDENT_STATUS_LABELS[incident.status]}
          </Badge>
        </span>
      </div>
      <p className="mt-1 text-xs text-fg-muted">
        Started {formatDateTime(incident.started_at)}
        {incident.resolved_at ? ` · resolved ${formatDateTime(incident.resolved_at)}` : ""}
      </p>
      <ol className="mt-3 flex flex-col gap-2">
        {incident.updates.map((update) => (
          <li key={`${update.at}-${update.status}`} className="text-sm">
            <span className="font-medium text-fg">{INCIDENT_STATUS_LABELS[update.status]}</span>{" "}
            <span className="text-xs text-fg-muted">{formatDateTime(update.at)}</span>
            <p className="mt-0.5 whitespace-pre-line text-fg">{update.message}</p>
          </li>
        ))}
      </ol>
    </article>
  );
}
