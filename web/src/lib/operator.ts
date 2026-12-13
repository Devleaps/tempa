/** The operator console (TEMPA-057): pure helpers shared by its pages, components and tests. */
import type {
  BilledTo,
  ClientOwner,
  ClientSort,
  CreatedTenant,
  InstallationHealth,
  LimitKey,
  OperatorTenant,
  OperatorTenantList,
  OperatorTenantQuery,
  ReplicaRefusals,
  SyncRunInfo,
  TenantInitialSetup,
  TenantKind,
  TenantStatus,
} from "./api-types";

/** What a new tenant starts with (TEMPA-120): the default packs that went live, and the ones left out. */
export function initialSetupNote(setup: TenantInitialSetup | null | undefined): string {
  if (!setup) return "";
  const packs = setup.packs.map((p) => `${p.pack} ${p.version}`).join(", ");
  const parts: string[] = [];
  if (packs && setup.published) parts.push(`It starts with ${packs}.`);
  else if (packs)
    parts.push(`Its initial setup with ${packs} is a draft: ${setup.publish_refused ?? "not published"}.`);
  if (setup.skipped.length) {
    parts.push(`Left out: ${setup.skipped.map((s) => `${s.pack} (${s.reason})`).join("; ")}.`);
  }
  return parts.join(" ");
}

export const STATUS_LABELS: Record<TenantStatus, string> = {
  active: "Active",
  suspended: "Suspended",
  deleting: "Being deleted",
};

export function statusTone(status: TenantStatus): "ok" | "warn" | "err" {
  return status === "active" ? "ok" : status === "suspended" ? "warn" : "err";
}

const TENANT_ID = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const RESERVED = new Set(["admin", "api", "operator", "system", "tempa", "www"]);
const DIRECTORY = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** Why a new tenant id would be refused, or null when it is fine (tempa-api checks it again). */
export function tenantIdProblem(value: string): string | null {
  if (!TENANT_ID.test(value)) {
    return "Lower-case letters, digits and hyphens, starting and ending with a letter or digit, at most 63.";
  }
  if (RESERVED.has(value)) return `"${value}" is reserved.`;
  return null;
}

/** Entra directory ids from free text (one per line, or separated by commas or spaces), lower-cased. */
export function parseDirectories(text: string): { ids: string[]; invalid: string[] } {
  const parts = text
    .split(/[\s,;]+/)
    .map((p) => p.trim().toLowerCase())
    .filter(Boolean);
  const ids = [...new Set(parts.filter((p) => DIRECTORY.test(p)))].sort();
  const invalid = [...new Set(parts.filter((p) => !DIRECTORY.test(p)))];
  return { ids, invalid };
}

/** What the consent link needs from tempa-web's Entra configuration (TEMPA-061); no secret. */
export interface ConsentApp {
  clientId: string;
  redirectUri: string;
  /** Microsoft sign-in for any organisation is on: customer directories can sign in at all. */
  multiTenant: boolean;
}

/**
 * The admin consent link for one Entra directory (TEMPA-061): a global admin of that directory opens it to
 * consent to Tempa's app registration for the whole organisation, so its people can sign in without each
 * being asked. Entra sends the browser back to the redirect URI (tempa-web's sign-in callback, which is
 * registered) with `admin_consent=True`. Null for anything that is not a directory id.
 */
export function adminConsentUrl(
  directory: string,
  app: Pick<ConsentApp, "clientId" | "redirectUri">,
): string | null {
  const id = directory.trim().toLowerCase();
  if (!DIRECTORY.test(id) || !app.clientId) return null;
  const url = new URL(`https://login.microsoftonline.com/${id}/adminconsent`);
  url.searchParams.set("client_id", app.clientId);
  url.searchParams.set("redirect_uri", app.redirectUri);
  return url.toString();
}

export const LIMIT_LABELS: Record<LimitKey, string> = {
  decide_per_minute: "Policy decisions (tenant)",
  decide_device_per_minute: "Policy decisions (per device)",
  profile_per_minute: "Profile fetches (tenant)",
  profile_device_per_minute: "Profile fetches (per device)",
  heartbeat_per_minute: "Heartbeats (tenant)",
  mcp_per_minute: "MCP tool calls (tenant)",
  mcp_session_per_minute: "MCP sessions (tenant)",
  ingest_per_minute: "Telemetry records (tenant)",
  config_upload_per_minute: "Config package uploads (tenant)",
  config_webhook_per_minute: "Config push webhooks (tenant)",
};

/**
 * The `limits` override from the editor's fields (limit key → text): an empty field means "the default",
 * a whole number 0 or more overrides it (0 turns the limit off). Null when no field overrides anything, so
 * the key is cleared. `invalid` names the fields that are not a whole number.
 */
export function limitsFromFields(fields: Partial<Record<LimitKey, string>>): {
  limits: Partial<Record<LimitKey, number>> | null;
  invalid: LimitKey[];
} {
  const limits: Partial<Record<LimitKey, number>> = {};
  const invalid: LimitKey[] = [];
  for (const [key, raw] of Object.entries(fields) as [LimitKey, string | undefined][]) {
    const text = (raw ?? "").trim();
    if (!text) continue;
    if (!/^\d+$/.test(text) || !Number.isSafeInteger(Number(text))) {
      invalid.push(key);
      continue;
    }
    limits[key] = Number(text);
  }
  return { limits: Object.keys(limits).length ? limits : null, invalid };
}

/** "45 min", "3 h", "12 d": how old a config version is. */
export function formatAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || seconds < 0) return "—";
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))} min`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h`;
  return `${Math.round(seconds / 86400)} d`;
}

/** A tenant can be deleted once it is suspended (or a delete was interrupted), never the home tenant. */
export function canDelete(tenant: Pick<OperatorTenant, "status" | "home">): boolean {
  return !tenant.home && tenant.status !== "active";
}

/** The typed confirmation of a delete: the tenant id, exactly. */
export function deleteConfirmed(typed: string, id: string): boolean {
  return typed.trim() === id;
}

export function refusedTotal(counters: ReplicaRefusals): number {
  return counters.refusals.reduce((sum, r) => sum + r.refused, 0);
}

const OUTCOMES: Record<SyncRunInfo["outcome"], string> = {
  ingested: "Ingested",
  up_to_date: "Up to date",
  skipped: "Skipped (no config source it may sync)",
  error: "Failed",
};

export function syncLabel(run: SyncRunInfo | null | undefined): string {
  if (!run) return "Not run on this replica";
  const what = OUTCOMES[run.outcome];
  return run.version ? `${what} ${run.version.slice(0, 7)}${run.status ? ` (${run.status})` : ""}` : what;
}

/** Where the export downloads from: tempa-web's own route, which streams tempa-api's answer. */
/** A tenant's page in the operator console. */
export function tenantPagePath(id: string): string {
  return `/operator/tenants/${encodeURIComponent(id)}`;
}

/** What a tenant's export holds (docs/operations.md, "Export"), said before it downloads (TEMPA-282). */
export const EXPORT_CONTENTS =
  "Every person's e-mail address, name and roles, invitations, devices, the config store and its versions, assets, profiles, the kill list and the whole audit log. Secrets, tokens and telemetry are left out.";

export function exportPath(id: string): string {
  return `/api/operator/tenants/${encodeURIComponent(id)}/export`;
}

/** A `YYYY-MM-DD` day from a search parameter, or undefined (tempa-api checks the range again). */
export function usageDay(value: string | undefined): string | undefined {
  return value && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(value)) ? value : undefined;
}

export interface HealthCheck {
  label: string;
  tone: "ok" | "warn" | "err" | "neutral";
  value: string;
  note?: string;
}

/** The installation's health as a list of checks: green, attention, wrong, or not applicable. */
export function healthChecks(health: InstallationHealth): HealthCheck[] {
  const { database: db, clickhouse: ch, telemetry, secret_store: secrets } = health;
  const failing = health.config_sync.tenants.filter((t) => t.last_run?.outcome === "error");
  return [
    { label: "API version", tone: "neutral", value: health.version, note: `replica ${health.replica}` },
    {
      label: "Database migration",
      tone: db.migration.up_to_date ? "ok" : "err",
      value: db.migration.current ?? "unknown",
      note: db.migration.up_to_date
        ? "at this release's head"
        : `this release expects ${db.migration.expected}`,
    },
    {
      label: "Row-level security",
      tone: db.rls === "enforced" ? "ok" : "err",
      value: db.rls,
      note: db.rls === "enforced" ? undefined : "tempa-api's database role bypasses the tenant policies",
    },
    {
      label: "ClickHouse",
      tone: !ch.configured ? "warn" : ch.reachable ? "ok" : "err",
      value: !ch.configured ? "not configured" : ch.reachable ? "reachable" : "unreachable",
      note: ch.error ?? (ch.configured ? undefined : "KPIs and the work board answer 503"),
    },
    {
      label: "Config sync",
      tone: !health.config_sync.enabled ? "warn" : failing.length ? "err" : "ok",
      value: health.config_sync.enabled
        ? `${health.config_sync.tenants.length} tenants with a config source`
        : "off (no GitHub token)",
      note: failing.length ? `failing: ${failing.map((t) => t.tenant).join(", ")}` : undefined,
    },
    {
      label: "Mail",
      tone: health.mail.configured ? "ok" : "neutral",
      value: health.mail.transport,
      note: health.mail.configured ? undefined : "invites are shared as links",
    },
    {
      label: "Secret store key",
      tone: secrets.kek_configured === null ? "neutral" : secrets.kek_configured ? "ok" : "err",
      value:
        secrets.kek_configured === null
          ? "not available yet"
          : secrets.kek_configured
            ? "configured"
            : "missing",
      note: secrets.note,
    },
    {
      label: "Telemetry ingest",
      tone: telemetry.ingest_configured ? "ok" : "warn",
      value: telemetry.ingest_configured ? "configured" : "off (secrets missing)",
    },
    {
      label: "Telemetry deletions",
      tone: telemetry.pending_deletions ? "warn" : "ok",
      value: `${telemetry.pending_deletions} pending`,
      note: telemetry.deletion_writer_configured ? "writer configured" : "no ClickHouse writer configured",
    },
    {
      label: "Rate limit refusals",
      tone: refusedTotal(health.rate_limits) ? "warn" : "ok",
      value: String(refusedTotal(health.rate_limits)),
      note: `since this replica started`,
    },
  ];
}

// --- the tenant list (TEMPA-253): searched, filtered, sorted and paged by tempa-api -------------------------

export const TENANT_PAGE_SIZE = 25;

/** The list's first page as the server renders it; the browser starts from it. */
export const FIRST_TENANT_PAGE: OperatorTenantQuery = {
  sort: "name",
  order: "asc",
  limit: TENANT_PAGE_SIZE,
  offset: 0,
};

/** The orders the list offers, as `sort:order`. */
export const TENANT_ORDERS: readonly { value: string; label: string }[] = [
  { value: "name:asc", label: "Name" },
  { value: "created_at:desc", label: "Newest first" },
  { value: "created_at:asc", label: "Oldest first" },
  { value: "status:asc", label: "Status" },
];

/** How a tenant relates to partners, for the operators' tables: "Partner", "Client of acme", or null. */
export function relationLabel(tenant: Pick<OperatorTenant, "kind" | "partner_id">): string | null {
  if (tenant.kind === "partner") return "Partner";
  if (tenant.partner_id) return `Client of ${tenant.partner_id}`;
  return null;
}

/** Where a tenant's first platform owner stands. */
export const OWNER_LABELS: Record<ClientOwner, string> = {
  joined: "Joined",
  invited: "Invited",
  expired: "Invite expired",
  none: "Not invited",
};

/** Every partner, for the create dialog and the partner filter (the most one page holds). */
export const PARTNERS_QUERY: OperatorTenantQuery = { kind: "partner", sort: "name", limit: 200 };

export interface TenantListState {
  search: string;
  status: TenantStatus | "";
  kind: TenantKind | "";
  /** A partner's id: its clients. */
  partner: string;
  billedTo: BilledTo | "";
  /** One of TENANT_ORDERS' values. */
  order: string;
  offset: number;
}

export const INITIAL_TENANT_LIST: TenantListState = {
  search: "",
  status: "",
  kind: "",
  partner: "",
  billedTo: "",
  order: "name:asc",
  offset: 0,
};

/** What the list asks tempa-api for: empty filters left out, the search trimmed. */
export function tenantListQuery(state: TenantListState): OperatorTenantQuery {
  const [sort, order] = state.order.split(":") as [ClientSort, "asc" | "desc"];
  const search = state.search.trim();
  return {
    ...(search ? { q: search } : {}),
    ...(state.status ? { status: state.status } : {}),
    ...(state.kind ? { kind: state.kind } : {}),
    ...(state.partner ? { partner: state.partner } : {}),
    ...(state.billedTo ? { billed_to: state.billedTo } : {}),
    sort,
    order,
    limit: TENANT_PAGE_SIZE,
    offset: state.offset,
  };
}

/** "26–50 of 120", from the server's count; "No tenants match" on an empty page. */
export function tenantPageText(page: Pick<OperatorTenantList, "offset" | "total" | "tenants">): string {
  if (!page.tenants.length) return page.total ? `None after ${page.total}` : "No tenants match";
  return `${page.offset + 1}–${page.offset + page.tenants.length} of ${page.total}`;
}

export const PAYER_LABELS: Record<BilledTo, string> = {
  client: "Itself",
  partner: "Its partner",
};

/**
 * Where to go once a tenant is created: its page. When no mail was sent, the single-use invite link is shown
 * first (it is shown only once), and the page opens when that dialog closes.
 */
export function afterTenantCreated(created: Pick<CreatedTenant, "id" | "platform_owner_invite">): {
  path: string;
  showLink: boolean;
} {
  return { path: tenantPagePath(created.id), showLink: Boolean(created.platform_owner_invite?.accept_url) };
}
