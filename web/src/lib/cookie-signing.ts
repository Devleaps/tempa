import { createHmac, timingSafeEqual } from "node:crypto";

/**
 * HMAC-SHA256 signing for every auth cookie, as in Bridge. The browser controls cookies; a value without a
 * valid MAC over its payload is treated as absent, so a hand-made or edited cookie means "not signed in".
 */

const DEV_SECRET = "tempa-web-dev-insecure-session-secret-do-not-use";
export const MIN_SECRET_LENGTH = 32;

/** The signing key. Required in production (fail closed); a fixed key only for `next dev`. */
export function sessionSecret(env: NodeJS.ProcessEnv = process.env): string {
  const secret = env.TEMPA_WEB_SESSION_SECRET;
  if (secret && secret.length >= MIN_SECRET_LENGTH) return secret;
  if (env.NODE_ENV === "production") {
    throw new Error(
      `TEMPA_WEB_SESSION_SECRET must be set (at least ${MIN_SECRET_LENGTH} characters) in production.`,
    );
  }
  return DEV_SECRET;
}

function mac(payload: string, secret: string): string {
  return createHmac("sha256", secret).update(payload).digest("base64url");
}

/** `<payload>.<mac>`, the value to store. */
export function signValue(payload: string, secret: string = sessionSecret()): string {
  return `${payload}.${mac(payload, secret)}`;
}

/** The payload when the MAC is valid, else null. Constant-time comparison. */
export function verifyValue(
  value: string | undefined | null,
  secret: string = sessionSecret(),
): string | null {
  if (!value) return null;
  const dot = value.lastIndexOf(".");
  if (dot <= 0) return null;
  const payload = value.slice(0, dot);
  const provided = Buffer.from(value.slice(dot + 1));
  const expected = Buffer.from(mac(payload, secret));
  if (provided.length !== expected.length) return null;
  return timingSafeEqual(provided, expected) ? payload : null;
}
