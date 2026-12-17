import "server-only";

import { redirect } from "next/navigation";
import { cache } from "react";
import { ApiError, createApiClient, type ApiClient } from "./api";
import type { Me, MyTenants } from "./api-types";
import { getAccessToken, getSession } from "./auth";
import { apiUrl } from "./env";

/**
 * The API client for this request, with the signed-in person's token and the tenant they chose in the
 * switcher (TEMPA-066). No token: back to sign-in.
 */
export const getApi = cache(async (): Promise<ApiClient> => {
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) redirect("/login");
  return createApiClient({
    baseUrl: apiUrl(),
    token,
    ...(session?.tenant ? { tenant: session.tenant } : {}),
  });
});

/** The tenants the viewer belongs to, for the switcher; null when the API cannot say (an older API). */
export const getMyTenants = cache(async (): Promise<MyTenants | null> => {
  const result = await load((api) => api.myTenants());
  return "data" in result ? result.data : null;
});

/**
 * Call the API and turn a 401 into a fresh sign-in. Every other error is returned for the page to show
 * (403 as "outside your part of the tree", 503 as "not available", ...).
 */
export async function load<T>(
  fn: (api: ApiClient) => Promise<T>,
): Promise<{ data: T } | { error: ApiError }> {
  const api = await getApi();
  try {
    return { data: await fn(api) };
  } catch (err) {
    if (err instanceof ApiError) {
      if (err.unauthorized) redirect("/login?error=session_expired");
      return { error: err };
    }
    throw err;
  }
}

/** `/v1/me`, once per request. */
export const getMe = cache(async (): Promise<{ data: Me } | { error: ApiError }> => load((api) => api.me()));

/** The viewer, or null when /v1/me failed (the layout shows that error instead of the page). */
export async function getViewer(): Promise<Me | null> {
  const me = await getMe();
  return "data" in me ? me.data : null;
}
