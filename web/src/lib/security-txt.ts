/**
 * `/.well-known/security.txt` (RFC 9116, TEMPA-129): where to report a vulnerability in Tempa.
 *
 * Everything comes from the environment, so no address is ever invented in code: without a valid
 * `TEMPA_WEB_SECURITY_CONTACT` the file does not exist (404). See SECURITY.md and docs/security/.
 */

export interface SecurityTxt {
  /** `mailto:`, `https://` or `tel:` URIs, in order of preference (RFC 9116 section 2.5.3). */
  contacts: string[];
  expires: Date;
  canonical: string | null;
  policy: string | null;
}

export const SECURITY_TXT_PATH = "/.well-known/security.txt";
/** RFC 9116 recommends an `Expires` less than a year ahead; this is the default when none is configured. */
export const DEFAULT_EXPIRY_DAYS = 364;
const DAY_MS = 86_400_000;

function contactUri(value: string): string | null {
  const uri = value.trim();
  if (/^mailto:[^\s@]+@[^\s@]+\.[^\s@]+$/i.test(uri)) return uri;
  if (/^tel:\+?[0-9() .-]+$/i.test(uri)) return uri;
  return httpsUrl(uri);
}

function httpsUrl(value: string | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value.trim());
    return url.protocol === "https:" ? url.toString() : null;
  } catch {
    return null;
  }
}

function expiry(value: string | undefined, now: Date): Date {
  const configured = value ? new Date(value.trim()) : null;
  if (configured && !Number.isNaN(configured.getTime())) return configured;
  return new Date(now.getTime() + DEFAULT_EXPIRY_DAYS * DAY_MS);
}

/** The file's fields from the environment, or null when no valid contact is configured (then: 404). */
export function securityTxtSettings(env: NodeJS.ProcessEnv, now: Date): SecurityTxt | null {
  const raw = (env.TEMPA_WEB_SECURITY_CONTACT ?? "").split(",").filter((c) => c.trim());
  const contacts = raw.map(contactUri);
  // One bad entry means the setting is wrong: publish nothing rather than half of it.
  if (contacts.length === 0 || contacts.some((c) => c === null)) return null;
  const origin = httpsUrl(env.TEMPA_WEB_URL);
  return {
    contacts: contacts as string[],
    expires: expiry(env.TEMPA_WEB_SECURITY_EXPIRES, now),
    canonical: origin ? new URL(SECURITY_TXT_PATH, origin).toString() : null,
    policy: httpsUrl(env.TEMPA_WEB_SECURITY_POLICY_URL),
  };
}

/** The file itself: one field per line, LF line ends (RFC 9116 section 2.2). */
export function securityTxt(s: SecurityTxt): string {
  const lines = [
    "# Reporting a vulnerability in Tempa (Devleaps). See the policy for scope and safe harbour.",
    ...s.contacts.map((c) => `Contact: ${c}`),
    `Expires: ${s.expires.toISOString().replace(/\.\d{3}Z$/, "Z")}`,
    "Preferred-Languages: en, nl",
  ];
  if (s.canonical) lines.push(`Canonical: ${s.canonical}`);
  if (s.policy) lines.push(`Policy: ${s.policy}`);
  return `${lines.join("\n")}\n`;
}
