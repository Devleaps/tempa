import { NextResponse, type NextRequest } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";
import { requestOrigin, sameOriginPost } from "@/lib/origin";
import { apiPublicUrl } from "@/lib/tempa-login";

export const dynamic = "force-dynamic";

const PROVIDER = /^[a-z]{2,32}$/;

/**
 * Add a login (TEMPA-212): the form on /settings/logins posts here. tempa-api makes a link request for the
 * signed-in person (`POST /v1/me/logins/start`), and the browser goes to tempa-api's sign-in for that
 * provider; tempa-api asks the person to confirm, adds the login and sends them back to /settings/logins.
 */
export async function POST(request: NextRequest) {
  const origin = requestOrigin(request);
  const back = (query: Record<string, string>) => {
    const url = new URL("/settings/logins", origin);
    for (const [key, value] of Object.entries(query)) url.searchParams.set(key, value);
    return NextResponse.redirect(url, 303);
  };
  if (!sameOriginPost(request)) return back({ error: "cross_site" });
  const form = await request.formData();
  const provider = form.get("provider");
  if (typeof provider !== "string" || !PROVIDER.test(provider)) return back({ error: "unknown_provider" });
  const token = await getAccessToken();
  if (!token) return NextResponse.redirect(new URL("/login?next=/settings/logins", origin), 303);
  const base = apiPublicUrl();
  if (!base) return back({ error: "not_configured" });
  try {
    const tenant = (await getSession())?.tenant ?? undefined;
    const started = await createApiClient({ baseUrl: apiUrl(), token, tenant }).startLoginLink(provider);
    // Only tempa-api's own sign-in start: never a redirect anywhere else.
    if (!started.path.startsWith(`/v1/auth/${provider}/start?link=`)) return back({ error: "failed" });
    const response = NextResponse.redirect(`${base}${started.path}`, 303);
    response.headers.set("referrer-policy", "no-referrer");
    return response;
  } catch (err) {
    return back({ error: err instanceof ApiError && err.status === 400 ? "unknown_provider" : "failed" });
  }
}
