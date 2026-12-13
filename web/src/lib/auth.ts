import "server-only";

import { cookies } from "next/headers";
import { ACCESS_TOKEN_COOKIE, SESSION_COOKIE, decodeSession, decodeToken, type Session } from "./session";

/** The signed-in person, from the signed session cookie, or null. */
export async function getSession(): Promise<Session | null> {
  const jar = await cookies();
  return decodeSession(jar.get(SESSION_COOKIE)?.value);
}

/**
 * The access token to call tempa-api with. The middleware has already refreshed it when it was due, so a
 * server component only reads it.
 */
export async function getAccessToken(): Promise<string | null> {
  const jar = await cookies();
  return decodeToken(jar.get(ACCESS_TOKEN_COOKIE)?.value);
}
