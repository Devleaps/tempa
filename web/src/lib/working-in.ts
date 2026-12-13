/**
 * Working in another tenant (TEMPA-252): which tenant the viewer acts in, the banner that says so, Open in client,
 * and the switcher's errors on the Overview. Pure: the layout, the Overview and a module's pages call it.
 */
import type { Me, MyTenants } from "./api-types";
import { OVERVIEW_HREF } from "./nav";

/** A tenant the viewer can name: its id and its name (the id when the API did not say). */
export interface NamedTenant {
  id: string;
  name: string;
}

/** The viewer works in `tenant`, not in `home`, the tenant they signed in to; `asPartner` when it is a client of it. */
export interface WorkingIn {
  tenant: NamedTenant;
  home: NamedTenant;
  asPartner: boolean;
}

type Viewer = Pick<Me, "tenant" | "signin_tenant" | "tenant_partner">;

/** A tenant's name from the person's tenants, or its id when they do not list it. */
export function tenantName(tenants: MyTenants | null | undefined, id: string): string {
  return tenants?.tenants.find((t) => t.id === id)?.name ?? id;
}

/** The name of the tenant the viewer works in, for the side menu; null before /v1/me answered. */
export function currentTenantName(
  me: Pick<Me, "tenant"> | null,
  tenants: MyTenants | null | undefined,
): string | null {
  const id = me?.tenant ?? tenants?.current;
  return id ? tenantName(tenants, id) : null;
}

/**
 * Whether the viewer works in a tenant other than the one they signed in to, and which. A partner's person in
 * one of the partner's clients works there `asPartner`. A login without a tenant of its own (TEMPA-113) has no
 * tenant to go back to, so it gets no banner.
 */
export function workingIn(me: Viewer | null, tenants: MyTenants | null | undefined): WorkingIn | null {
  const home = me?.signin_tenant;
  if (!me || !home || me.tenant === home) return null;
  return {
    tenant: { id: me.tenant, name: tenantName(tenants, me.tenant) },
    home: { id: home, name: tenantName(tenants, home) },
    asPartner: me.tenant_partner === home,
  };
}

/** The tenants the person holds a role in: only those can they switch into without a grant first. */
export function heldTenants(tenants: MyTenants | null | undefined): string[] {
  return tenants?.tenants.filter((t) => t.roles.length > 0).map((t) => t.id) ?? [];
}

/** Where `/api/tenant` lands after a switch: the Overview past the landing redirect for Open in client. */
export function switchLanding(to: unknown): string {
  return to === "overview" ? OVERVIEW_HREF : "/";
}

/**
 * Open in client: give yourself the chosen role first when you hold none there, then switch. The grant goes
 * through the partner API like any other (its rules, its audit); a refused grant switches nothing.
 */
export async function openInClient(steps: {
  held: boolean;
  grant: () => Promise<unknown>;
  switchTo: () => void;
}): Promise<void> {
  if (!steps.held) await steps.grant();
  steps.switchTo();
}

const TENANT_ERRORS: Record<string, string> = {
  not_member:
    "You were not switched: you hold no role in that tenant. For a client, give yourself a role on its page under Clients first.",
  cross_site:
    "You were not switched: the request did not come from this page. Use the switcher in the header.",
  failed: "You were not switched: Tempa could not reach that tenant. Try again in a moment.",
};

/** The sentence for `/?tenant_error=`, which `/api/tenant` sets when a switch fails; null for none. */
export function tenantErrorText(code: string | string[] | undefined): string | null {
  if (typeof code !== "string" || !code) return null;
  return TENANT_ERRORS[code] ?? TENANT_ERRORS.failed!;
}
