/**
 * The public contact form (TEMPA-109): what it asks, how it becomes tempa-api's `POST /v1/contact`, and how the
 * answer is told to the visitor. tempa-api validates everything again and files the request in Bridge; this
 * app only checks enough to say what is missing, and never puts the visitor's data in a URL.
 */
import { ApiError, createApiClient } from "./api";
import type { ContactKind, ContactRequest, TeamSize } from "./api-types";
import { apiUrl } from "./env";

export const CONTACT_KINDS: { value: ContactKind; label: string }[] = [
  { value: "demo", label: "Access for my team" },
  { value: "enterprise", label: "An enterprise offer" },
  { value: "question", label: "A question" },
];

export const TEAM_SIZES: TeamSize[] = ["1-10", "11-50", "51-200", "201-1000", "1000+"];

export function isContactKind(value: unknown): value is ContactKind {
  return CONTACT_KINDS.some((kind) => kind.value === value);
}

function isTeamSize(value: string): value is TeamSize {
  return (TEAM_SIZES as string[]).includes(value);
}

function text(form: FormData, name: string): string {
  const value = form.get(name);
  return typeof value === "string" ? value.trim() : "";
}

/** The form's fields as tempa-api's request; null when something required is missing or not a choice offered. */
export function contactRequest(form: FormData): ContactRequest | null {
  const kind = text(form, "kind");
  const size = text(form, "team_size");
  const request = {
    request_id: text(form, "request_id"),
    name: text(form, "name"),
    email: text(form, "email"),
    company: text(form, "company"),
  };
  if (!isContactKind(kind) || (size && !isTeamSize(size))) return null;
  if (Object.values(request).some((value) => !value)) return null;
  return {
    ...request,
    kind,
    role: text(form, "role"),
    team_size: size && isTeamSize(size) ? size : null,
    message: text(form, "message"),
    // The honeypot goes along as it is: tempa-api drops the request quietly when it is filled.
    website: text(form, "website"),
  };
}

/** The query the page shows after a submit: `sent`, or an error code (never the visitor's data). */
export function contactOutcome(error: unknown): Record<string, string> {
  if (error === null) return { sent: "1" };
  if (!(error instanceof ApiError)) return { error: "failed" };
  if (error.status === 400 || error.status === 422) return { error: "invalid" };
  if (error.status === 429) return { error: "rate_limited" };
  if (error.status === 503) return { error: "unavailable" };
  return { error: "failed" };
}

export const CONTACT_ERRORS: Record<string, string> = {
  invalid: "Please fill in your name, a work e-mail address and your company.",
  rate_limited: "That was a lot of requests in a short time. Please try again in a minute.",
  unavailable: "The form is not open right now. Please use the e-mail link below.",
  failed: "Your request could not be delivered. Please try again later, or use the e-mail link below.",
  cross_site: "The form could not be sent from there. Please use the form on this page.",
};

/** Whether the form is on (Bridge configured); off when tempa-api cannot say within 0.8 seconds. */
export async function isContactOpen(fetchImpl: typeof fetch = fetch, timeoutMs = 800): Promise<boolean> {
  const timed: typeof fetch = (input, init) =>
    fetchImpl(input, { ...init, signal: AbortSignal.timeout(timeoutMs) });
  try {
    return (await createApiClient({ baseUrl: apiUrl(), fetch: timed }).contactStatus()).enabled;
  } catch {
    return false;
  }
}

/** Send the request to tempa-api for the visitor, with their X-Forwarded-For for its limit per address. */
export async function submitContact(
  request: ContactRequest,
  forwardedFor: string | null,
  fetchImpl?: typeof fetch,
): Promise<void> {
  await createApiClient({
    baseUrl: apiUrl(),
    ...(forwardedFor ? { forwardedFor } : {}),
    ...(fetchImpl ? { fetch: fetchImpl } : {}),
  }).submitContact(request);
}
