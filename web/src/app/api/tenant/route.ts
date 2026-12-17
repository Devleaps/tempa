import { NextResponse, type NextRequest } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";
import { requestOrigin, sameOriginPost } from "@/lib/origin";
import {
  SESSION_COOKIE,
  cookieOptions,
  encodeSession,
  isTenantId,
  sessionMaxAge,
  sessionTenant,
  withTenant,
} from "@/lib/session";
import { switchLanding } from "@/lib/working-in";

export const dynamic = "force-dynamic";

/**
 * The tenant switcher (TEMPA-066, form post from the header). tempa-api decides: the switch is recorded with
 * `POST /v1/auth/login` in the chosen tenant, which answers 403 unless the person belongs to it. Only then
 * does the session carry the tenant; every later call sends it as `X-Tempa-Tenant`. An empty choice goes
 * back to the tenant the sign-in belongs to. Lands on the dashboard: node pages belong to one tenant. Open in
 * client (TEMPA-252) posts `to=overview` to land on the client's Overview, past the landing redirect. A refused
 * switch lands on the Overview with `tenant_error`, which it shows.
 */
export async function POST(request: NextRequest) {
  const origin = requestOrigin(request);
  const home = (error?: string) =>
    NextResponse.redirect(new URL(error ? `/?tenant_error=${error}` : "/", origin), 303);
  if (!sameOriginPost(request)) return home("cross_site");
  const [session, token] = await Promise.all([getSession(), getAccessToken()]);
  if (!session || !token) return NextResponse.redirect(new URL("/login", origin), 303);
  const form = await request.formData().catch(() => null);
  const landing = switchLanding(form?.get("to"));
  const wanted = form?.get("tenant");
  const tenant = isTenantId(wanted) ? wanted : undefined;
  try {
    const me = await createApiClient({ baseUrl: apiUrl(), token, ...(tenant ? { tenant } : {}) }).login();
    const response = NextResponse.redirect(new URL(landing, origin), 303);
    response.cookies.set(
      SESSION_COOKIE,
      encodeSession(withTenant(session, sessionTenant(me))),
      cookieOptions(sessionMaxAge(session)),
    );
    return response;
  } catch (err) {
    return home(err instanceof ApiError && err.forbidden ? "not_member" : "failed");
  }
}
