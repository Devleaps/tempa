/**
 * The public home page (TEMPA-101). The core has none: `/` is the console, so a visitor without a sign-in goes to
 * the sign-in page. A module may bring one at `HOME_PATH` (Devleaps' own site, in the cloud module); then the
 * middleware rewrites a visitor's `/` to it, and it is also public on its own.
 */
import { MODULE_PUBLIC_PAGES } from "@/generated/module-pages";
import { sessionEnded, type Session } from "./session";

export const HOME_PATH = "/home";

/** Whether this build has a public home page: one of its modules brings `HOME_PATH`. */
export const HAS_HOME_PAGE = MODULE_PUBLIC_PAGES.includes(HOME_PATH);

/**
 * A Kubernetes probe of `/` (the clusters' readinessProbe): answered by the middleware with a plain 200, like
 * `/api/health`, so readiness never waits on the home page, which may ask tempa-api for its call to action.
 */
export function isProbeOfRoot(pathname: string, headers: Headers): boolean {
  return pathname === "/" && /^kube-probe\//i.test(headers.get("user-agent") ?? "");
}

/**
 * Where the middleware sends a request for `pathname` instead, or null to let it through as it is: a visitor's
 * `/` to the home page, when the build has one.
 */
export function homeRewrite(
  pathname: string,
  isSignedIn: boolean,
  hasHomePage: boolean = HAS_HOME_PAGE,
): string | null {
  return pathname === "/" && !isSignedIn && hasHomePage ? HOME_PATH : null;
}

/**
 * Whether the request carries a sign-in the gate would accept: a verified session and access token, not a dev
 * session in production, not past its end. An access token that is due still counts; the gate renews it.
 */
export function signedIn(
  session: Session | null,
  token: string | null,
  production: boolean,
  now: number = Date.now(),
): boolean {
  if (!session || !token) return false;
  if (session.via === "dev" && production) return false;
  return !sessionEnded(session, now);
}

export interface Action {
  href: string;
  label: string;
  /** A link off this site (the contact URL), not a page of it. */
  external: boolean;
}

/**
 * The core's call to action of the public pages: an application for access through the contact page (TEMPA-109),
 * which offers the form or, while that is off, the contact link. A module may give another (its `publicAction`
 * slot, `publicAction` in module-slots.ts).
 */
export const APPLY_ACTION: Action = {
  href: "/contact?kind=demo",
  label: "Apply for access",
  external: false,
};
