/**
 * The invite accept link (TEMPA-064). `/invite/<token>` is the link in the mail (or the one the admin
 * shared). It moves the token into a short-lived httpOnly cookie and sends the person to `/invite`, so the
 * token leaves the address bar at once and never reaches client-side code. `/invite` needs the normal
 * sign-in (the middleware sends people to /login and back), then offers to accept; accepting posts to
 * `/api/invite/accept`, which calls tempa-api with the token from the cookie and the person's session.
 */
import { ApiError } from "./api";
import { signValue, verifyValue } from "./cookie-signing";
import { cookieName } from "./session";

/** `__Host-` in production, and its value signed (TEMPA-230): nobody can plant an invite in someone's browser. */
export const INVITE_COOKIE = cookieName("tempa_invite");
/** Long enough to sign in, short enough not to linger. */
export const INVITE_COOKIE_MAX_AGE = 60 * 60;

/** Tokens look like `tinv_` + 43 url-safe characters; anything else is not worth a cookie. */
export function isInviteToken(value: string | undefined | null): value is string {
  return !!value && /^tinv_[A-Za-z0-9_-]{20,128}$/.test(value);
}

/** The invite cookie's value for a token: signed. */
export function encodeInviteCookie(token: string, secret?: string): string {
  return signValue(token, secret);
}

/** The token from an invite cookie this app signed, or null (unsigned, edited or not a token). */
export function inviteFromCookie(value: string | undefined | null, secret?: string): string | null {
  const token = verifyValue(value, secret);
  return isInviteToken(token) ? token : null;
}

export type InviteError =
  "not_found" | "expired" | "used" | "withdrawn" | "failed" | "cross_site" | "confirm" | "address";

export const INVITE_ERRORS: Record<InviteError, string> = {
  not_found: "This invite link is not valid. Ask whoever invited you for a new link.",
  expired: "This invite has expired. Ask whoever invited you for a new one.",
  used: "This invite was already used. Each invite link works once.",
  withdrawn: "This invite was withdrawn. Ask whoever invited you for a new one.",
  failed: "The invite could not be accepted right now. Try again in a moment.",
  cross_site: "The request did not come from this page. Open the invite link again.",
  confirm:
    "This invite was sent to another address. Confirm below that you want to accept it with this account.",
  address:
    "This invite gives more than the developer role and was sent to another address: only that address can accept it. Ask whoever invited you to invite the address you signed in with.",
};

/**
 * The invite a sign-in carries to tempa-api (TEMPA-222): only one started to come back to /invite, so an
 * invite cookie planted or left behind never steers an unrelated sign-in into another organisation.
 */
export function inviteForSignIn(
  cookie: string | undefined | null,
  next: string,
  secret?: string,
): string | null {
  const path = next.split(/[?#]/, 1)[0];
  return path === "/invite" ? inviteFromCookie(cookie, secret) : null;
}

/**
 * What the /invite page offers for an invite and the signed-in address (TEMPA-222), as tempa-api decides it:
 * `match` the invite is for this address; `confirm` it is for another one, a developer invite the person
 * may accept after confirming; `refused` another address and a role above developer: only the invited
 * address can accept it. (tempa-api also counts another login of the person whose provider verified the
 * invited address; the page then still asks, and the accept goes through.)
 */
export function inviteDecision(
  invitation: { email: string; role: string },
  signedInAs: string | null | undefined,
): "match" | "confirm" | "refused" {
  if (signedInAs && signedInAs.trim().toLowerCase() === invitation.email.trim().toLowerCase()) return "match";
  return invitation.role === "developer" ? "confirm" : "refused";
}

/** What a failed accept means for the person, and whether the token is now worth nothing. */
export function inviteError(err: unknown): { error: InviteError; spent: boolean } {
  if (!(err instanceof ApiError)) return { error: "failed", spent: false };
  if (err.status === 404) return { error: "not_found", spent: true };
  // Another address (TEMPA-222): confirm a developer invite; a higher role needs the invited address.
  if (err.status === 409) return { error: "confirm", spent: false };
  if (err.status === 403 && /only that address/i.test(err.detail)) return { error: "address", spent: false };
  if (err.status === 410) {
    if (/expired/i.test(err.detail)) return { error: "expired", spent: true };
    if (/withdrawn/i.test(err.detail)) return { error: "withdrawn", spent: true };
    return { error: "used", spent: true };
  }
  return { error: "failed", spent: false };
}
