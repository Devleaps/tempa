"use client";

import { Building2 } from "lucide-react";
import type { MyTenant } from "@/lib/api-types";

/**
 * The tenant switcher in the header (TEMPA-066): shown when the person belongs to more than one tenant.
 * Choosing one posts to /api/tenant, where tempa-api checks the membership before the session changes.
 * Without JavaScript the Switch button submits the form.
 */
export function TenantSwitcher({ tenants, current }: { tenants: MyTenant[]; current: string }) {
  if (tenants.length < 2) return null;
  return (
    <form action="/api/tenant" method="post" className="flex items-center gap-2">
      <Building2 className="size-4 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.5} />
      <label htmlFor="tenant-switcher" className="sr-only">
        Tenant
      </label>
      <select
        id="tenant-switcher"
        name="tenant"
        defaultValue={switcherValue(tenants, current)}
        onChange={(event) => event.currentTarget.form?.requestSubmit()}
        className="h-9 max-w-[12rem] truncate rounded-md border border-line bg-bg px-2 text-sm text-fg"
        title="Switch tenant"
      >
        {tenants.map((tenant) => (
          <option
            key={tenant.id}
            value={tenant.signin ? "" : tenant.id}
            disabled={!tenant.current && !!tenant.status && tenant.status !== "active"}
          >
            {tenant.name}
            {tenant.signin ? " (your sign-in)" : ""}
            {tenant.status && tenant.status !== "active" ? ` (${tenant.status})` : ""}
          </option>
        ))}
      </select>
      <noscript>
        <button type="submit" className="h-9 rounded-md border border-line px-2 text-sm">
          Switch
        </button>
      </noscript>
    </form>
  );
}

/** The select's value for a tenant: empty for the sign-in's own (the session then carries none). */
export function switcherValue(tenants: MyTenant[], current: string): string {
  const found = tenants.find((t) => t.id === current);
  return !found || found.signin ? "" : found.id;
}
