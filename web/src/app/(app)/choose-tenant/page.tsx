import type { Metadata } from "next";
import { BrandLogo, PoweredBy } from "@/components/branding";
import { Card, Mono, PageHeader, secondaryButtonClass } from "@/components/ui";
import type { Branding } from "@/lib/branding";
import { publicBranding } from "@/lib/branding-server";
import { getMyTenants } from "@/lib/server-api";

export const metadata: Metadata = { title: "Choose a tenant" };
export const dynamic = "force-dynamic";

/**
 * After a sign-in without a tenant of its own (a Microsoft directory no tenant claims) by someone who belongs
 * to several tenants (TEMPA-113): which one to work in. Each choice posts to /api/tenant, where tempa-api
 * checks the membership, as the switcher in the header does for later switches. A branded client (#676) shows
 * with its logo and display name, and "Powered by Tempa · Devleaps".
 */
export default async function ChooseTenantPage() {
  const mine = await getMyTenants();
  const tenants = mine?.tenants ?? [];
  const brandings = await Promise.all(tenants.map((tenant) => publicBranding(tenant.id)));
  const branded = new Map<string, Branding>();
  tenants.forEach((tenant, i) => {
    const found = brandings[i];
    if (found) branded.set(tenant.id, found);
  });
  return (
    <>
      <PageHeader
        eyebrow="Sign-in"
        title="Choose a tenant"
        description="You belong to more than one Tempa tenant. Choose the one to work in; the switcher in the header changes it later."
      />
      <Card>
        <ul className="flex flex-col gap-2">
          {tenants.map((tenant) => {
            const inactive = !!tenant.status && tenant.status !== "active";
            const branding = branded.get(tenant.id);
            return (
              <li key={tenant.id}>
                <form action="/api/tenant" method="post">
                  <input type="hidden" name="tenant" value={tenant.id} />
                  <button
                    type="submit"
                    className={`${secondaryButtonClass} w-full justify-between`}
                    disabled={inactive}
                    aria-disabled={inactive}
                  >
                    {branding ? (
                      <span className="flex min-w-0 items-center gap-2">
                        <BrandLogo branding={branding} className="h-5 max-w-24" />
                        <span>
                          {branding.display_name}
                          {inactive ? ` (${tenant.status})` : ""}
                        </span>
                      </span>
                    ) : (
                      <span>
                        {tenant.name}
                        {inactive ? ` (${tenant.status})` : ""}
                      </span>
                    )}
                    <Mono>{tenant.id}</Mono>
                  </button>
                  {branding ? <PoweredBy className="mt-1 ml-1" /> : null}
                </form>
              </li>
            );
          })}
        </ul>
      </Card>
    </>
  );
}
