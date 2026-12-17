import { Building2, TriangleAlert } from "lucide-react";
import type { WorkingIn } from "@/lib/working-in";

/**
 * The band across the top of every page while the viewer works in a tenant other than their own (TEMPA-252):
 * which tenant, as whose partner, and one click back. Back posts an empty choice to /api/tenant, which returns
 * the session to the tenant the sign-in belongs to.
 */
export function TenantBanner({ working }: { working: WorkingIn }) {
  const { tenant, home, asPartner } = working;
  return (
    <div
      role="region"
      aria-label="The tenant you are working in"
      className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 bg-accent px-4 py-2 text-sm text-on-accent sm:px-6"
    >
      <p className="flex min-w-0 items-center gap-2">
        <Building2 className="size-4 shrink-0" aria-hidden strokeWidth={2} />
        <span className="min-w-0">
          Working in <strong className="font-semibold">{tenant.name}</strong>
          {asPartner ? " as partner" : ""}
          <span className="sr-only"> ({tenant.id})</span>
        </span>
      </p>
      <form action="/api/tenant" method="post">
        <button
          type="submit"
          className="h-8 rounded-md border border-on-accent px-3 font-medium hover:bg-on-accent hover:text-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-on-accent"
        >
          Back to {home.name}
        </button>
      </form>
    </div>
  );
}

/** Why the last switch failed (`/?tenant_error=`), on the Overview. */
export function TenantSwitchError({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <div
      role="alert"
      className="mb-4 flex items-start gap-2 rounded-md border border-err/30 bg-err/10 px-4 py-3 text-sm text-fg"
    >
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-err" aria-hidden />
      <p>{text}</p>
    </div>
  );
}
