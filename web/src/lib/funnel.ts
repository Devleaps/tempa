/**
 * Cookie-less funnel analytics (TEMPA-108). This app's server reports a view of a public page to tempa-api
 * (`POST /v1/funnel/visits`), which keeps one number per page per day: no script runs in the browser, no
 * cookie is set, and nothing about the visitor (address, user agent, referrer) leaves this server. The pages are
 * tempa-api's `FunnelPage` values; a page the build does not have is never viewed, so never counted.
 */
import { createApiClient } from "./api";
import type { FunnelPage } from "./api-types";
import { apiUrl, funnelToken } from "./env";

/** The public pages whose views count, by path. */
export const FUNNEL_PAGES: Record<string, FunnelPage> = {
  "/home": "home", // also a visitor's "/", which the middleware rewrites to it (TEMPA-101)
  "/pricing": "pricing",
  "/signup": "signup",
};

const BOT = /bot|crawl|spider|slurp|preview|monitor|probe|headless|curl|wget|python|java\/|go-http|uptime/i;

/**
 * The page a request views, when it counts: a GET of a funnel page that a person's browser asked for, not a
 * prefetch and not an obvious robot. The user agent is only looked at here, never sent or stored.
 */
export function countedPage(method: string, pathname: string, headers: Headers): FunnelPage | null {
  if (method !== "GET") return null;
  const page = FUNNEL_PAGES[pathname];
  if (!page) return null;
  if (headers.has("next-router-prefetch")) return null;
  const purpose = `${headers.get("purpose") ?? ""} ${headers.get("sec-purpose") ?? ""}`;
  if (/prefetch|prerender/i.test(purpose)) return null;
  const agent = headers.get("user-agent") ?? "";
  if (!agent || BOT.test(agent)) return null;
  return page;
}

/**
 * Report one view; a failure is ignored (the page never waits on, or fails because of, a count). tempa-api
 * counts only with this server's `TEMPA_WEB_FUNNEL_TOKEN` (its `TEMPA_FUNNEL_TOKEN`, TEMPA-234); without one
 * nothing is sent.
 */
export async function recordVisit(page: FunnelPage, fetchImpl?: typeof fetch): Promise<void> {
  const token = funnelToken();
  if (!token) return;
  try {
    await createApiClient({
      baseUrl: apiUrl(),
      token,
      ...(fetchImpl ? { fetch: fetchImpl } : {}),
    }).recordVisit(page);
  } catch {
    // Counting is best effort.
  }
}
