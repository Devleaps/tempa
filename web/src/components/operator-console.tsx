"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import type {
  CreatedTenant,
  OperatorTenant,
  OperatorTenantList,
  TelemetryDeletionList,
} from "@/lib/api-types";
import {
  FIRST_TENANT_PAGE,
  INITIAL_TENANT_LIST,
  PARTNERS_QUERY,
  PAYER_LABELS,
  STATUS_LABELS,
  TENANT_ORDERS,
  afterTenantCreated,
  tenantListQuery,
  tenantPageText,
  type TenantListState,
} from "@/lib/operator";
import { useSettled } from "./library-view";
import { ListPager } from "./list-pager";
import {
  CreateTenantDialog,
  InviteLinkDialog,
  TenantActionDialogs,
  message,
  operatorApi,
} from "./operator-actions";
import { TelemetryDeletionsTable, TenantsTable, type TenantAction } from "./operator-tables";
import { Card, buttonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

export const TENANTS_KEY = ["operator", "tenants"];
export const DELETIONS_KEY = ["operator", "telemetry-deletions"];
const PARTNERS_KEY = [...TENANTS_KEY, PARTNERS_QUERY];

/** Search, status, kind, partner, payer and order for the tenant list; each change starts at the first page. */
function TenantFilters({
  state,
  onChange,
  partners,
  billing,
}: {
  state: TenantListState;
  onChange: (change: Partial<TenantListState>) => void;
  partners: readonly OperatorTenant[];
  billing: boolean;
}) {
  const select = (
    id: string,
    label: string,
    value: string,
    change: (value: string) => Partial<TenantListState>,
    options: readonly [string, string][],
  ) => (
    <div>
      <label htmlFor={id} className={labelClass}>
        {label}
      </label>
      <select
        id={id}
        className={inputClass}
        value={value}
        onChange={(e) => onChange({ ...change(e.target.value), offset: 0 })}
      >
        {options.map(([v, text]) => (
          <option key={v} value={v}>
            {text}
          </option>
        ))}
      </select>
    </div>
  );
  return (
    <form
      role="search"
      aria-label="Search the tenants"
      className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-[2fr_1fr_1fr_1fr_1fr_1fr]"
      onSubmit={(e) => e.preventDefault()}
    >
      <div>
        <label htmlFor="tenants-q" className={labelClass}>
          Search
        </label>
        <input
          id="tenants-q"
          type="search"
          className={inputClass}
          placeholder="Name or id"
          value={state.search}
          onChange={(e) => onChange({ search: e.target.value, offset: 0 })}
        />
      </div>
      {select("tenants-status", "Status", state.status, (v) => ({ status: v as TenantListState["status"] }), [
        ["", "Any status"],
        ...(["active", "suspended", "deleting"] as const).map(
          (s) => [s, STATUS_LABELS[s]] as [string, string],
        ),
      ])}
      {select("tenants-kind", "Kind", state.kind, (v) => ({ kind: v as TenantListState["kind"] }), [
        ["", "Any kind"],
        ["partner", "Partners"],
        ["standard", "Not a partner"],
      ])}
      {select("tenants-partner", "Partner", state.partner, (v) => ({ partner: v }), [
        ["", "Any partner"],
        ...partners.map((p) => [p.id, `Clients of ${p.name}`] as [string, string]),
      ])}
      {billing
        ? select(
            "tenants-payer",
            "Paid by",
            state.billedTo,
            (v) => ({ billedTo: v as TenantListState["billedTo"] }),
            [
              ["", "Anyone"],
              ["client", PAYER_LABELS.client],
              ["partner", PAYER_LABELS.partner],
            ],
          )
        : null}
      {select(
        "tenants-order",
        "Order",
        state.order,
        (v) => ({ order: v }),
        TENANT_ORDERS.map((o) => [o.value, o.label] as [string, string]),
      )}
    </form>
  );
}

/**
 * The operator's tenants (TEMPA-057): status, counts, config, refusals, plan, partner, payer and owner per
 * tenant, searched, filtered, sorted and paged by tempa-api (TEMPA-253), with create (on a plan, as a partner's
 * client with its payer; its page opens next), suspend, reactivate, export and delete; below them the pending
 * telemetry deletions with retry. Reads and writes through TanStack Query and the BFF proxy, starting from the
 * page the server rendered.
 */
export function OperatorTenantsView({
  initial,
  deletions: initialDeletions,
}: {
  initial: OperatorTenantList;
  deletions: TelemetryDeletionList | null;
}) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [list, setList] = useState<TenantListState>(INITIAL_TENANT_LIST);
  const search = useSettled(list.search, 300);
  const query = tenantListQuery({ ...list, search });
  const first = JSON.stringify(query) === JSON.stringify(FIRST_TENANT_PAGE);
  const tenants = useQuery({
    queryKey: [...TENANTS_KEY, query],
    queryFn: () => operatorApi.operatorTenants(query),
    initialData: first ? initial : undefined,
    placeholderData: keepPreviousData,
  });
  const page = tenants.data ?? initial;
  const partners = useQuery({
    queryKey: PARTNERS_KEY,
    queryFn: () => operatorApi.operatorTenants(PARTNERS_QUERY),
    enabled: !initial.dedicated,
  });
  const partnerList = partners.data?.tenants ?? [];
  const deletions = useQuery({
    queryKey: DELETIONS_KEY,
    queryFn: () => operatorApi.telemetryDeletions(true),
    initialData: initialDeletions ?? undefined,
  });
  const [status, setStatus] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<CreatedTenant | null>(null);
  const [action, setAction] = useState<{ kind: TenantAction; tenant: OperatorTenant } | null>(null);
  const filtered = Boolean(query.q || query.status || query.kind || query.partner || query.billed_to);

  const refresh = (text: string) => {
    setStatus(text);
    void queryClient.invalidateQueries({ queryKey: ["operator"] });
  };
  const retry = useMutation({
    mutationFn: () => operatorApi.runTelemetryDeletions(),
    onSuccess: (result) =>
      refresh(
        `${result.deletions.filter((d) => d.status === "deleted").length} of ${result.deletions.length} telemetry deletions done.`,
      ),
  });

  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="mb-4 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {tenants.error ? (
        <p role="alert" className="mb-4 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(tenants.error)}
        </p>
      ) : null}

      <Card
        title="Tenants"
        description={`Counts are live; config sync and 429s are this replica's (${page.replica}).${
          tenants.isFetching ? " Updating…" : ""
        }`}
        actions={
          // A dedicated installation serves one tenant and creates none (TEMPA-059).
          page.dedicated ? null : (
            <button type="button" className={buttonClass} onClick={() => setCreating(true)}>
              <Plus className="size-4" aria-hidden />
              New tenant
            </button>
          )
        }
        className="mb-4"
      >
        {page.dedicated ? null : (
          <TenantFilters
            state={list}
            onChange={(change) => setList((l) => ({ ...l, ...change }))}
            partners={partnerList}
            billing={page.billing_enabled}
          />
        )}
        <TenantsTable
          tenants={page.tenants}
          filtered={filtered}
          onAction={(kind, tenant) => setAction({ kind, tenant })}
        />
        <ListPager
          page={page}
          text={tenantPageText(page)}
          label="Tenant pages"
          onOffset={(offset) => setList((l) => ({ ...l, offset }))}
        />
      </Card>

      <Card
        title="Pending telemetry deletions"
        description="Deleted tenants whose telemetry ClickHouse has not deleted yet. A pending one only blocks re-using the tenant id."
        actions={
          deletions.data?.deletions.length ? (
            <button
              type="button"
              className={secondaryButtonClass}
              disabled={retry.isPending}
              onClick={() => retry.mutate()}
            >
              Retry all
            </button>
          ) : null
        }
      >
        {deletions.data ? (
          <TelemetryDeletionsTable deletions={deletions.data.deletions} />
        ) : (
          <p className="text-sm text-fg-muted">{deletions.error ? message(deletions.error) : "Loading…"}</p>
        )}
        {retry.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(retry.error)}
          </p>
        ) : null}
      </Card>

      <CreateTenantDialog
        open={creating}
        onClose={() => setCreating(false)}
        description="It starts active with its tenant node and no config; its page opens next. Logins come from the Entra directories you give it."
        planChoice={{
          plans: page.plans,
          defaultPlan: page.default_plan,
          payer: page.billing_enabled,
          partners: partnerList.map((p) => ({ id: p.id, name: p.name })),
        }}
        onCreated={(tenant) => {
          setCreating(false);
          void queryClient.invalidateQueries({ queryKey: ["operator"] });
          const next = afterTenantCreated(tenant);
          if (next.showLink) setCreated(tenant);
          else router.push(next.path);
        }}
      />
      <InviteLinkDialog
        tenant={created}
        onClose={() => {
          if (created) router.push(afterTenantCreated(created).path);
          setCreated(null);
        }}
      />
      <TenantActionDialogs action={action} onClose={() => setAction(null)} onDone={(text) => refresh(text)} />
    </>
  );
}
