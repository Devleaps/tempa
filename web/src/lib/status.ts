/** The public status page and the operators' incidents (TEMPA-131): pure helpers for pages and tests. */
import type {
  ComponentStatus,
  IncidentSeverity,
  IncidentStatus,
  PublicIncident,
  PublicStatus,
} from "./api-types";

export const COMPONENT_LABELS: Record<ComponentStatus, string> = {
  operational: "Operational",
  degraded: "Degraded",
  outage: "Outage",
};

export const HEADLINES: Record<ComponentStatus, string> = {
  operational: "All systems operational",
  degraded: "Some systems are degraded",
  outage: "Tempa has an outage",
};

export function componentTone(status: ComponentStatus): "ok" | "warn" | "err" {
  return status === "operational" ? "ok" : status === "degraded" ? "warn" : "err";
}

export const INCIDENT_STATUS_LABELS: Record<IncidentStatus, string> = {
  investigating: "Investigating",
  identified: "Identified",
  monitoring: "Monitoring",
  resolved: "Resolved",
};

export const SEVERITY_LABELS: Record<IncidentSeverity, string> = {
  sev1: "SEV1 · critical",
  sev2: "SEV2 · major",
  sev3: "SEV3 · minor",
  sev4: "SEV4 · notice",
};

export const SEVERITIES = Object.keys(SEVERITY_LABELS) as IncidentSeverity[];
export const INCIDENT_STATUSES = Object.keys(INCIDENT_STATUS_LABELS) as IncidentStatus[];

/**
 * What the page shows when tempa-api cannot be reached at all: the API is out, and nothing else can be
 * vouched for. The page itself (tempa-web) is up, since it answers.
 */
export function unreachable(now: Date): PublicStatus {
  return {
    status: "outage",
    components: [
      { id: "api", name: "API: profiles, policy decisions and sign-in", status: "outage" },
      { id: "web", name: "Admin console", status: "operational" },
    ],
    incidents: [],
    updated_at: now.toISOString(),
  };
}

/** Open incidents first (newest first), then the resolved ones of the last week. */
export function splitIncidents(incidents: PublicIncident[]): {
  open: PublicIncident[];
  resolved: PublicIncident[];
} {
  return {
    open: incidents.filter((i) => i.status !== "resolved"),
    resolved: incidents.filter((i) => i.status === "resolved"),
  };
}

/** An incident form's checked components, in the catalogue's order; an error when there are none. */
export function checkedComponents(
  catalogue: Record<string, string>,
  checked: Record<string, boolean>,
): { components: string[]; problem: string | null } {
  const components = Object.keys(catalogue).filter((id) => checked[id]);
  return { components, problem: components.length ? null : "Pick at least one component." };
}
