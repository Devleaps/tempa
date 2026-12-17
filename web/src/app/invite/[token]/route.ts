import { NextResponse, type NextRequest } from "next/server";
import { INVITE_COOKIE, INVITE_COOKIE_MAX_AGE, encodeInviteCookie, isInviteToken } from "@/lib/invite";
import { requestOrigin } from "@/lib/origin";
import { cookieOptions } from "@/lib/session";

export const dynamic = "force-dynamic";

/**
 * The link in an invite: keep the token in a short-lived httpOnly cookie and continue at /invite (which
 * needs the normal sign-in). Public, so a signed-out person keeps the token across the sign-in.
 */
export async function GET(request: NextRequest, { params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  const target = new URL("/invite", requestOrigin(request));
  if (!isInviteToken(token)) target.searchParams.set("error", "not_found");
  const response = NextResponse.redirect(target, 303);
  response.headers.set("referrer-policy", "no-referrer");
  response.headers.set("cache-control", "no-store");
  if (isInviteToken(token))
    response.cookies.set(INVITE_COOKIE, encodeInviteCookie(token), cookieOptions(INVITE_COOKIE_MAX_AGE));
  return response;
}
