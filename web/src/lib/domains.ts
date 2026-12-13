/** Verified domains and join requests (TEMPA-065): pure helpers, shared by their components and tests. */
import type { DomainCheck, DomainStatus, JoinPolicy, TenantDomain } from "./api-types";

export const STATUS_LABELS: Record<DomainStatus, string> = {
  pending: "Not verified",
  verified: "Verified",
  lapsed: "Record gone",
};

export const STATUS_TONE: Record<DomainStatus, "ok" | "err" | "neutral"> = {
  pending: "neutral",
  verified: "ok",
  lapsed: "err",
};

export const POLICY_LABELS: Record<JoinPolicy, string> = {
  off: "Off",
  join: "Join as developer",
  approval: "Ask an admin",
};

export const POLICY_HELP: Record<JoinPolicy, string> = {
  off: "Nobody joins through this domain; invite people instead.",
  join: "Someone who signs in with an address at this domain, verified by their login provider, gets the developer role on the chosen node.",
  approval:
    "Someone who signs in with an address at this domain, verified by their login provider, asks to join; an admin of the chosen node approves or denies in People.",
};

/** What the domain does for sign-ins right now, in one line. */
export function joinSummary(domain: TenantDomain): string {
  if (domain.join_policy === "off") return "Joining is off.";
  const where = domain.default_node ? ` on ${domain.default_node}` : "";
  const what = domain.join_policy === "join" ? `join as developer${where}` : `ask to join${where}`;
  if (domain.status !== "verified") return `People will ${what} once the domain is verified.`;
  return `People with a verified address here ${what}.`;
}

/** The outcome of "Verify now" for the status line. */
export function checkMessage({ domain, check }: DomainCheck): string {
  switch (check.result) {
    case "match":
      return `${domain.domain} is verified.`;
    case "missing":
      return `No TXT record at ${domain.record.name} yet. DNS changes can take a while to show; try again later.`;
    case "mismatch":
      return `${domain.record.name} has TXT records, but none with the value Tempa gave. Check the value and try again.`;
    case "error":
      return `The DNS lookup failed (${check.detail}). Nothing changed; try again later.`;
  }
}

/** A domain name as the person types it, roughly: the API decides. */
export function looksLikeDomain(value: string): boolean {
  const v = value.trim().replace(/^@/, "").replace(/\.$/, "");
  return v.length <= 253 && /^[^\s@/:]+\.[^\s@/:.]+$/.test(v);
}
