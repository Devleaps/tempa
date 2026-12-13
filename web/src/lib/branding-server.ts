import "server-only";

import { cache } from "react";
import { createApiClient } from "./api";
import { isTenantSlug, parseBranding, type Branding } from "./branding";
import { apiUrl } from "./env";
import { load } from "./server-api";

/** The signed-in tenant's branding (#676), once per request; null without, or when tempa-api cannot say. */
export const getTenantBranding = cache(async (): Promise<Branding | null> => {
  const result = await load((api) => api.tenantBranding());
  return "data" in result ? parseBranding(result.data.branding) : null;
});

/**
 * A tenant's branding before (or around) a sign-in: the sign-in page with `?tenant=`, the invite and the
 * choose-tenant pages. Null for anything that is not a tenant id, a tenant without branding, or no answer.
 */
export const publicBranding = cache(async (tenant: string | null | undefined): Promise<Branding | null> => {
  if (!isTenantSlug(tenant)) return null;
  try {
    return parseBranding(await createApiClient({ baseUrl: apiUrl() }).publicBranding(tenant));
  } catch {
    return null;
  }
});
