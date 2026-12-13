import { NextResponse, type NextRequest } from "next/server";
import { createApiClient } from "@/lib/api";
import { getAccessToken } from "@/lib/auth";
import { apiUrl } from "@/lib/env";
import { INVITE_COOKIE, inviteError, inviteFromCookie } from "@/lib/invite";
import { requestOrigin, sameOriginPost } from "@/lib/origin";
import { expireCookie, isTenantId } from "@/lib/session";

export const dynamic = "force-dynamic";

/**
 * Accept the invite in the cookie as the signed-in person (form post from /invite). `confirm_mismatch=1`: the
 * person confirmed accepting an invite sent to another address (TEMPA-222). The session stays in its
 * organisation: /invite then offers "Switch to <organisation>" from the person's own tenants (server data),
 * and shows nothing the query could inject.
 */
export async function POST(request: NextRequest) {
  const origin = requestOrigin(request);
  const back = (query: Record<string, string>) => {
    const url = new URL("/invite", origin);
    for (const [key, value] of Object.entries(query)) url.searchParams.set(key, value);
    return NextResponse.redirect(url, 303);
  };
  if (!sameOriginPost(request)) return back({ error: "cross_site" });
  const token = inviteFromCookie(request.cookies.get(INVITE_COOKIE)?.value);
  if (!token) return back({ error: "not_found" });
  const accessToken = await getAccessToken();
  if (!accessToken) return NextResponse.redirect(new URL("/login?next=/invite", origin), 303);
  const form = await request.formData().catch(() => null);
  const confirmed = form?.get("confirm_mismatch") === "1";

  try {
    const { tenant } = await createApiClient({ baseUrl: apiUrl(), token: accessToken }).acceptInvite(
      token,
      confirmed,
    );
    const response = back(isTenantId(tenant) ? { accepted: tenant } : { accepted: "1" });
    expireCookie(response.cookies, INVITE_COOKIE);
    return response;
  } catch (err) {
    const { error, spent } = inviteError(err);
    const response = back({ error });
    if (spent) expireCookie(response.cookies, INVITE_COOKIE);
    return response;
  }
}
