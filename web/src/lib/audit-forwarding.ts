/**
 * Audit forwarding to a SIEM (TEMPA-133, docs/audit.md "Forwarding"): pure helpers for the Settings page
 * (components/audit-forwarding-view.tsx). The form checks what tempa-api checks so most mistakes show before
 * anything is sent; tempa-api checks it all again, also that the host is public, and its message is shown.
 */
import type {
  AuditForwarding,
  AuditForwardingBody,
  AuditForwardingKind,
  AuditForwardingSecretName,
  ForwardingSecretValue,
} from "./api-types";
import { relativeTime } from "./format";

export const MAX_URL = 2048;
export const MAX_HEADERS = 20;
const MIN_WEBHOOK_SECRET = 16;
const HEADER_NAME = /^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$/;

export const SECRET_NAMES: Record<AuditForwardingKind, AuditForwardingSecretName> = {
  webhook: "audit_webhook_secret",
  otlp: "audit_otlp_credential",
};

export const KIND_LABELS: Record<AuditForwardingKind, string> = {
  webhook: "Webhook, signed with HMAC-SHA256",
  otlp: "OTLP/HTTP logs endpoint",
};

/** What the secret is called in the form, per kind. */
export const SECRET_LABELS: Record<AuditForwardingKind, string> = {
  webhook: "signing secret",
  otlp: "headers to send",
};

/** Why tempa-api would refuse this URL, or null. The host being public is checked by tempa-api only. */
export function checkDestinationUrl(url: string): string | null {
  // eslint-disable-next-line no-control-regex -- tempa-api refuses control characters too
  if (!url || url.length > MAX_URL || url !== url.trim() || /[\x00-\x20\x7f]/.test(url)) {
    return `A destination URL is 1 to ${MAX_URL} characters without spaces.`;
  }
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return "Not a valid URL (check the host and port).";
  }
  if (parsed.protocol !== "https:") return "A destination URL is https://.";
  if (parsed.username || parsed.password) {
    return "No credentials in the URL: store them as the destination's secret.";
  }
  if (url.includes("?") || url.includes("#")) {
    return "A destination URL has no query string or fragment (credentials go in the secret).";
  }
  if (!parsed.hostname) return "A destination URL names a host.";
  if (parsed.port && parsed.port !== "443") {
    return "A destination listens on port 443 (tempa-api's egress allows no other).";
  }
  return null;
}

/** The OTLP endpoint's headers from the form: one `Name: value` per line. */
export function parseHeaders(text: string): { headers: Record<string, string> } | { error: string } {
  const headers: Record<string, string> = {};
  const seen = new Set<string>();
  const lines = text.split(/\r?\n/);
  for (const [i, line] of lines.entries()) {
    if (!line.trim()) continue;
    const colon = line.indexOf(":");
    if (colon < 0) return { error: `Line ${i + 1}: write each header as Name: value.` };
    const name = line.slice(0, colon).trim();
    const value = line.slice(colon + 1).trim();
    if (!HEADER_NAME.test(name)) {
      return { error: `Line ${i + 1}: a header name is letters, digits and !#$%&'*+.^_\`|~- only.` };
    }
    if (!value) return { error: `Line ${i + 1}: the header ${name} has no value.` };
    if (seen.has(name.toLowerCase())) return { error: `Line ${i + 1}: the header ${name} is there twice.` };
    seen.add(name.toLowerCase());
    headers[name] = value;
  }
  const count = Object.keys(headers).length;
  if (count > MAX_HEADERS) return { error: `At most ${MAX_HEADERS} headers.` };
  if (count === 0) return { error: "Fill in at least one header, such as Authorization: Bearer …" };
  return { headers };
}

export interface ForwardingStatus {
  label: string;
  tone: "ok" | "warn" | "err" | "neutral";
  detail: string;
}

function waiting(pending: number): string {
  if (pending === 0) return "Every entry has been delivered.";
  return pending === 1
    ? "1 entry waits for the next delivery."
    : `${pending} entries wait for the next delivery.`;
}

/** One badge and a sentence for the destination's state, worst first. */
export function forwardingStatus(
  f: AuditForwarding | null,
  intervalSeconds: number,
  now: Date = new Date(),
): ForwardingStatus {
  if (!f) return { label: "Off", tone: "neutral", detail: "The audit log is not forwarded." };
  if (!f.enabled) {
    return {
      label: "Paused",
      tone: "warn",
      detail: `Delivery is paused: nothing is sent until you turn it back on. ${waiting(f.pending)}`,
    };
  }
  if (!f.has_secret) {
    return {
      label: "Secret missing",
      tone: "err",
      detail: `The ${SECRET_LABELS[f.kind]} (${f.secret_name}) is not stored, so nothing can be sent. Change the destination and fill it in.`,
    };
  }
  if (f.failures > 0) {
    const next = f.next_attempt_at ? ` Next try ${relativeTime(f.next_attempt_at, now)}.` : "";
    const times = f.failures === 1 ? "1 delivery failed" : `${f.failures} deliveries failed in a row`;
    return {
      label: "Failing",
      tone: "err",
      detail: `${times}: ${f.last_error ?? "no reason recorded"}.${next} ${waiting(f.pending)}`,
    };
  }
  if (intervalSeconds <= 0) {
    return {
      label: "Not running",
      tone: "warn",
      detail:
        "The installation turned the delivery job off (TEMPA_AUDIT_FORWARD_SECONDS is 0), so nothing is sent. Ask your operator.",
    };
  }
  if (!f.last_success_at) {
    return { label: "Waiting", tone: "neutral", detail: `No delivery yet. ${waiting(f.pending)}` };
  }
  return { label: "Delivering", tone: "ok", detail: waiting(f.pending) };
}

/** The form as typed. The secret fields always start empty: a stored secret is never shown. */
export interface ForwardingForm {
  kind: AuditForwardingKind;
  url: string;
  enabled: boolean;
  /** `keep`: leave the position where it is (a new destination starts from the next entry). */
  start: "keep" | "now" | "beginning";
  /** The webhook's signing secret. */
  secret: string;
  /** The OTLP endpoint's headers, one `Name: value` per line. */
  headers: string;
}

export function forwardingForm(f: AuditForwarding | null): ForwardingForm {
  return {
    kind: f?.kind ?? "webhook",
    url: f?.url ?? "",
    enabled: f?.enabled ?? true,
    start: f ? "keep" : "now",
    secret: "",
    headers: "",
  };
}

export interface ForwardingSave {
  body: AuditForwardingBody;
  /** The secret to store first; null keeps the stored one. */
  secret: { name: AuditForwardingSecretName; value: ForwardingSecretValue } | null;
}

function secretFromForm(form: ForwardingForm): ForwardingSecretValue | { error: string } | null {
  if (form.kind === "otlp") {
    if (!form.headers.trim()) return null;
    return parseHeaders(form.headers);
  }
  const secret = form.secret.trim();
  if (!secret) return null;
  if (/[\r\n\t]/.test(secret)) return { error: "The signing secret is one line." };
  if (secret.length < MIN_WEBHOOK_SECRET) {
    return {
      error: `The signing secret is at least ${MIN_WEBHOOK_SECRET} characters (openssl rand -base64 32).`,
    };
  }
  return { value: secret };
}

/**
 * What to send, or what is wrong. `stored`: the names of the tenant's secrets; a kind whose secret is not
 * stored needs one in the form, as tempa-api refuses a destination without it.
 */
export function forwardingFromForm(
  form: ForwardingForm,
  stored: ReadonlySet<string>,
  existing: AuditForwarding | null,
): ForwardingSave | { error: string } {
  const url = form.url.trim();
  const invalid = checkDestinationUrl(url);
  if (invalid) return { error: invalid };
  const name = SECRET_NAMES[form.kind];
  const secret = secretFromForm(form);
  if (secret && "error" in secret) return secret;
  if (!secret && !stored.has(name)) {
    return {
      error: `Fill in the ${SECRET_LABELS[form.kind]}: ${form.kind === "otlp" ? "they are" : "it is"} not stored yet.`,
    };
  }
  const start = form.start === "keep" ? (existing ? undefined : "now") : form.start;
  const body: AuditForwardingBody = { kind: form.kind, url, enabled: form.enabled };
  if (start) body.start = start;
  return { body, secret: secret ? { name, value: secret } : null };
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return url;
  }
}

/** What saving does, for the confirmation. */
export function saveEffect(body: AuditForwardingBody, existing: AuditForwarding | null): string {
  const host = hostOf(body.url);
  const from =
    body.start === "beginning"
      ? "the whole audit log, from its first entry"
      : body.start === "now" || !existing
        ? "every audit entry from now on"
        : "the audit log from where it left off";
  const delivery = body.enabled
    ? `Tempa sends ${from} to ${host}, at least once.`
    : `Delivery is paused: nothing goes to ${host} until you turn it on, then ${from}.`;
  return `${delivery} Audit entries name people (who did what), so only send them to a system your organisation controls. The change is recorded in the audit log.`;
}
