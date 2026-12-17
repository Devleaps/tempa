import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type {
  InstallationHealth,
  OperatorTenant,
  OperatorTenantList,
  TelemetryDeletion,
} from "@/lib/api-types";
import { healthChecks } from "@/lib/operator";
import { OperatorTenantsView } from "./operator-console";
import { ConsentLinks } from "./operator-tenant";
import { SupportTree, TelemetryDeletionsTable, TenantActionButtons, TenantsTable } from "./operator-tables";
import { QueryProvider } from "./query-provider";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ refresh: () => undefined, push: () => undefined }),
}));

const noop = () => undefined;

function tenant(over: Partial<OperatorTenant> = {}): OperatorTenant {
  return {
    id: "acme",
    name: "Acme",
    status: "active",
    status_reason: null,
    status_changed_at: null,
    home: false,
    entra_tenant_ids: [],
    created_at: "2026-11-01T10:00:00Z",
    counts: { users: 12, devices_active_30d: 7, nodes: 5 },
    live_config: { sha: "0123456789abcdef", published_at: "2026-11-01T10:00:00Z", age_seconds: 7200 },
    latest_config: { sha: "0123456789abcdef", status: "live", created_at: null, errors: 0 },
    config_sync: null,
    rate_limits: { replica: "api-1", since: "", refusals: [{ limit: "decide", refused: 3 }] },
    plan: null,
    ...over,
  };
}

describe("TenantsTable", () => {
  it("shows status, counts, config and refusals with a link to the tenant", () => {
    const html = renderToStaticMarkup(
      <TenantsTable
        tenants={[tenant(), tenant({ id: "devleaps", name: "Devleaps", home: true })]}
        onAction={noop}
      />,
    );
    expect(html).toContain('href="/operator/tenants/acme"');
    expect(html).toContain(">Active<");
    expect(html).toContain(">12<");
    expect(html).toContain(">7<");
    expect(html).toContain("0123456");
    expect(html).toContain("2 h");
    expect(html).toContain(">3<");
    expect(html).toContain(">home<");
    expect(html).toContain('role="region"'); // scrolls sideways on a phone instead of the page
  });

  it("says so when there are no tenants", () => {
    expect(renderToStaticMarkup(<TenantsTable tenants={[]} onAction={noop} />)).toContain("No tenants yet");
  });

  it("shows each tenant's plan, partner, who pays and whether its owner joined (TEMPA-253)", () => {
    const html = renderToStaticMarkup(
      <TenantsTable
        tenants={[
          tenant({
            plan: { id: "team", name: "Team", assigned: true },
            partner_id: "devleaps",
            billed_to: "partner",
            owner: "joined",
          }),
          tenant({
            id: "globex",
            name: "Globex",
            plan: { id: "free", name: "Free", assigned: false },
            billed_to: "client",
            owner: "invited",
          }),
          tenant({ id: "zeta", name: "Zeta", owner: "expired" }),
        ]}
        onAction={noop}
      />,
    );
    for (const heading of [">Plan<", ">Partner<", ">Paid by<", ">Owner<"]) expect(html).toContain(heading);
    expect(html).toContain("Team");
    expect(html).toContain("Free (default)");
    expect(html).toContain('href="/operator/tenants/devleaps"');
    expect(html).toContain("Its partner");
    expect(html).toContain("Itself");
    expect(html).toContain("Joined");
    expect(html).toContain("Invited");
    expect(html).toContain("Invite expired");
  });

  it("says nothing matches when a search or filter is on", () => {
    const html = renderToStaticMarkup(<TenantsTable tenants={[]} onAction={noop} filtered />);
    expect(html).toContain("No tenants match");
    expect(html).not.toContain("No tenants yet");
  });
});

describe("TenantActionButtons", () => {
  const html = (t: OperatorTenant) =>
    renderToStaticMarkup(<TenantActionButtons tenant={t} onAction={noop} />);

  it("offers suspend and export for an active tenant, never delete", () => {
    const active = html(tenant());
    expect(active).toContain('aria-label="Suspend acme"');
    expect(active).toContain('aria-label="Export all data of acme"');
    expect(active).not.toContain("Delete");
  });

  it("starts no export before the confirmation (TEMPA-282)", () => {
    const active = html(tenant());
    expect(active).not.toContain('action="/api/operator/tenants/acme/export"');
    expect(active).not.toContain('method="post"');
    expect(active).not.toContain('type="submit"');
  });

  it("offers reactivate and delete once suspended", () => {
    const suspended = html(tenant({ status: "suspended", status_reason: "unpaid" }));
    expect(suspended).toContain('aria-label="Reactivate acme"');
    expect(suspended).toContain('aria-label="Delete acme"');
    expect(suspended).not.toContain("Suspend acme");
  });

  it("never offers to suspend or delete the home tenant", () => {
    const home = html(tenant({ id: "devleaps", home: true }));
    expect(home).not.toContain("Suspend");
    expect(home).not.toContain("Delete");
    expect(home).toContain("Export");
  });
});

describe("TelemetryDeletionsTable", () => {
  it("lists pending deletions with their last error", () => {
    const deletion: TelemetryDeletion = {
      id: "j1",
      tenant: "globex",
      requested_by: "ops@example.com",
      requested_at: "2026-11-01T10:00:00Z",
      attempts: 2,
      last_error: "ConnectError: clickhouse is down",
      completed_at: null,
      status: "pending",
    };
    const html = renderToStaticMarkup(<TelemetryDeletionsTable deletions={[deletion]} />);
    expect(html).toContain("globex");
    expect(html).toContain("clickhouse is down");
    expect(renderToStaticMarkup(<TelemetryDeletionsTable deletions={[]} />)).toContain("Nothing pending");
  });
});

describe("SupportTree", () => {
  it("offers each node's effective profile", () => {
    const html = renderToStaticMarkup(
      <SupportTree
        nodes={[
          { id: "acme", kind: "tenant", name: "Acme", parent: null, path: "acme", repos: [] },
          { id: "team-a", kind: "team", name: "Team A", parent: "acme", path: "acme.team-a", repos: [] },
        ]}
        onProfile={noop}
      />,
    );
    expect(html).toContain('aria-label="Effective profile of team-a"');
    expect(html).toContain("padding-left:1rem");
  });
});

describe("OperatorTenantsView", () => {
  const list = (over: Partial<OperatorTenantList> = {}): OperatorTenantList => ({
    replica: "api-1",
    tenants: [tenant()],
    total: 1,
    offset: 0,
    limit: 25,
    next_offset: null,
    plans: [{ id: "free", name: "Free" }],
    default_plan: "free",
    billing_enabled: false,
    ...over,
  });

  it("renders the server's state with a create button and the pending deletions", () => {
    const html = renderToStaticMarkup(
      <QueryProvider>
        <OperatorTenantsView initial={list()} deletions={{ deletions: [] }} />
      </QueryProvider>,
    );
    expect(html).toContain("New tenant");
    expect(html).toContain("this replica&#x27;s (api-1)");
    expect(html).toContain("Nothing pending");
  });

  it("searches, filters and pages on the server (TEMPA-253)", () => {
    const html = renderToStaticMarkup(
      <QueryProvider>
        <OperatorTenantsView
          initial={list({ total: 60, next_offset: 25, billing_enabled: true })}
          deletions={{ deletions: [] }}
        />
      </QueryProvider>,
    );
    for (const id of ["tenants-q", "tenants-status", "tenants-kind", "tenants-partner", "tenants-payer"]) {
      expect(html).toContain(`id="${id}"`);
    }
    expect(html).toContain('aria-label="Tenant pages"');
    expect(html).toContain("1–1 of 60");
  });

  it("asks who pays only once billing is on, and offers no filters on a dedicated installation", () => {
    const off = renderToStaticMarkup(
      <QueryProvider>
        <OperatorTenantsView initial={list()} deletions={{ deletions: [] }} />
      </QueryProvider>,
    );
    expect(off).not.toContain('id="tenants-payer"');
    const dedicated = renderToStaticMarkup(
      <QueryProvider>
        <OperatorTenantsView initial={list({ dedicated: true })} deletions={{ deletions: [] }} />
      </QueryProvider>,
    );
    expect(dedicated).not.toContain('id="tenants-q"');
    expect(dedicated).not.toContain("New tenant");
  });
});

describe("healthChecks", () => {
  const health: InstallationHealth = {
    version: "0.5.0",
    replica: "api-1",
    database: { rls: "enforced", migration: { current: "0011", expected: "0011", up_to_date: true } },
    clickhouse: { configured: true, reachable: false, error: "ConnectError" },
    config_sync: {
      replica: "api-1",
      enabled: true,
      tenants: [
        {
          tenant: "devleaps",
          repo: "Devleaps/tempa-config-example",
          interval_seconds: 300,
          last_run: {
            tenant: "devleaps",
            at: "",
            trigger: "catch_up",
            outcome: "error",
            version: null,
            status: null,
            error: "KeyError",
          },
          last_error: null,
        },
      ],
    },
    mail: { transport: "none", configured: false },
    secret_store: { kek_configured: null, note: "TEMPA-053" },
    telemetry: { ingest_configured: true, deletion_writer_configured: false, pending_deletions: 1 },
    operators: 1,
    rate_limits: { replica: "api-1", since: "", refusals: [] },
  };

  it("turns the health answer into checks with a tone each", () => {
    const checks = Object.fromEntries(healthChecks(health).map((c) => [c.label, c]));
    expect(checks["Database migration"]!.tone).toBe("ok");
    expect(checks["Row-level security"]!.tone).toBe("ok");
    expect(checks["ClickHouse"]).toMatchObject({ tone: "err", value: "unreachable", note: "ConnectError" });
    expect(checks["Config sync"]).toMatchObject({ tone: "err", note: "failing: devleaps" });
    expect(checks["Secret store key"]).toMatchObject({ tone: "neutral", value: "not available yet" });
    expect(checks["Telemetry deletions"]).toMatchObject({ tone: "warn", value: "1 pending" });
    expect(checks["Rate limit refusals"]!.tone).toBe("ok");
    const behind = healthChecks({
      ...health,
      database: { rls: "bypassed", migration: { current: "0009", expected: "0011", up_to_date: false } },
    });
    expect(behind.find((c) => c.label === "Database migration")!.tone).toBe("err");
    expect(behind.find((c) => c.label === "Row-level security")!.tone).toBe("err");
  });
});

describe("ConsentLinks", () => {
  const app = { clientId: "cid-1", redirectUri: "https://tempa.test/api/auth/callback", multiTenant: true };
  const dir = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";

  it("shows a read-only admin consent link per assigned directory", () => {
    const html = renderToStaticMarkup(<ConsentLinks directories={[dir]} app={app} />);
    expect(html).toContain(`https://login.microsoftonline.com/${dir}/adminconsent?client_id=cid-1`);
    expect(html).toContain('readOnly=""');
    expect(html).not.toContain("TEMPA_WEB_ENTRA_MULTI_TENANT");
  });

  it("says when any organisation is off, when nothing is assigned and when Entra is not configured", () => {
    const off = renderToStaticMarkup(<ConsentLinks directories={[]} app={{ ...app, multiTenant: false }} />);
    expect(off).toContain("TEMPA_WEB_ENTRA_MULTI_TENANT");
    expect(off).toContain("No Entra directories are assigned");
    expect(renderToStaticMarkup(<ConsentLinks directories={[dir]} app={null} />)).toContain("not configured");
  });
});
