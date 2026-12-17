import { createHash, randomBytes } from "node:crypto";
import { NextResponse, type NextRequest } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";
import {
  CONNECT_COOKIE,
  CONNECT_COOKIE_PATH,
  CONNECT_COOKIE_SECONDS,
  ENDPOINT_NAME,
  safeAuthorizeUrl,
} from "@/lib/mcp-servers";
import { sameOriginPost } from "@/lib/origin";
import { apiPublicUrl } from "@/lib/tempa-login";

export const dynamic = "force-dynamic";

/** The browser binding: a random cookie value, and the hash tempa-api keeps with the flow. */
function newBinding(): { value: string; hash: string } {
  const value = randomBytes(32).toString("base64url");
  return { value, hash: createHash("sha256").update(value).digest("hex") };
}

function fail(status: number, detail: string): NextResponse {
  return NextResponse.json({ detail }, { status, headers: { "cache-control": "no-store" } });
}

/**
 * Connect to an MCP server you sign in to yourself (TEMPA-283): Me, MCP servers calls this with
 * `{"endpoint"}`. It binds this browser to the flow (an httpOnly cookie only tempa-api's callback reads; the
 * flow keeps its hash), asks tempa-api to start it for the signed-in person, and answers the authorization
 * server's URL, which the page then opens. Not a form post that redirects: the page's `form-action` policy
 * would refuse a redirect to the server.
 */
export async function POST(request: NextRequest) {
  if (!sameOriginPost(request)) return fail(403, "Connect from Tempa's own page.");
  const body: unknown = await request.json().catch(() => null);
  const endpoint = (body as { endpoint?: unknown } | null)?.endpoint;
  if (typeof endpoint !== "string" || !ENDPOINT_NAME.test(endpoint)) return fail(400, "Unknown MCP server.");
  const token = await getAccessToken();
  if (!token) return fail(401, "Your session ended. Reload the page to sign in again.");
  const binding = newBinding();
  try {
    const tenant = (await getSession())?.tenant ?? undefined;
    const started = await createApiClient({ baseUrl: apiUrl(), token, tenant }).startSignIn(
      endpoint,
      binding.hash,
    );
    const url = safeAuthorizeUrl(started.authorize_url);
    if (!url) return fail(502, "The MCP server's sign-in address is not an https URL.");
    const response = NextResponse.json({ authorize_url: url }, { headers: { "cache-control": "no-store" } });
    response.cookies.set(CONNECT_COOKIE, binding.value, {
      httpOnly: true,
      sameSite: "lax",
      secure: (apiPublicUrl() ?? "").startsWith("https://"),
      path: CONNECT_COOKIE_PATH,
      maxAge: CONNECT_COOKIE_SECONDS,
    });
    return response;
  } catch (err) {
    if (err instanceof ApiError) return fail(err.status || 502, err.detail);
    return fail(502, "tempa-api could not be reached.");
  }
}
