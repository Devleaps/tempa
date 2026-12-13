import { NextResponse, type NextRequest } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";
import { setupParams } from "@/lib/github-app";
import { requestOrigin } from "@/lib/origin";

export const dynamic = "force-dynamic";

/**
 * The GitHub App's Setup URL (TEMPA-080): GitHub sends the browser here after the app is installed, with the
 * installation id and the `state` tempa-api signed when the install started. tempa-api binds the installation
 * only when the state is this tenant's and this person's (CSRF), so this GET is safe to follow. Back to the
 * Config source page with the outcome.
 */
export async function GET(request: NextRequest) {
  const origin = requestOrigin(request);
  const back = (query: Record<string, string>) => {
    const url = new URL("/config/source", origin);
    for (const [key, value] of Object.entries(query)) url.searchParams.set(key, value);
    url.hash = "source";
    return NextResponse.redirect(url, 303);
  };
  const params = setupParams(request.nextUrl.searchParams);
  if (!params) return back({ github_app: "invalid" });
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) return NextResponse.redirect(new URL("/login?next=/config/source", origin), 303);
  const tenant = session?.tenant ? { tenant: session.tenant } : {};
  try {
    await createApiClient({ baseUrl: apiUrl(), token, ...tenant }).bindGithubApp(params);
    return back({ github_app: "bound" });
  } catch (err) {
    if (err instanceof ApiError) return back({ github_app: "refused", reason: err.detail.slice(0, 200) });
    throw err;
  }
}
