/**
 * Library pack subscriptions on the Config page (TEMPA-118): pure helpers. A subscription pins a pack version
 * on a node; subscribing, updating and unsubscribing are drafts the platform owner reviews and publishes (a
 * git tenant commits their files instead). Browsing the library is TEMPA-121.
 */
import type { LibraryPackSummary, PackSubscription, ProposalOutcome } from "./api-types";

export const STATUS_TONE: Record<PackSubscription["status"], "ok" | "neutral" | "strong" | "err"> = {
  pending: "neutral",
  active: "ok",
  unsubscribing: "neutral",
  ended: "neutral",
};

/** What a subscription's status means, in a sentence. */
export function statusText(sub: PackSubscription): string {
  switch (sub.status) {
    case "pending":
      return "Waiting for its draft to go live.";
    case "unsubscribing":
      return "Waiting for the draft that removes it to go live.";
    case "ended":
      return "Ended: the pack is no longer in the config.";
    default:
      if (sub.proposal) return `Update to ${sub.proposal.version} proposed.`;
      if (sub.update_available && sub.latest) {
        return sub.proposals
          ? `Version ${sub.latest} is out: Tempa proposes it shortly.`
          : `Version ${sub.latest} is out (proposals are off).`;
      }
      return "Up to date.";
  }
}

/**
 * Where a pack comes from, for its row: "from <partner>" for the partner that manages the tenant (TEMPA-169),
 * else its publisher ("tempa" for the installation's own). Null when the library does not know it any more.
 */
export function sourceLabel(
  pack:
    | Pick<PackSubscription, "publisher" | "from_partner">
    | Pick<LibraryPackSummary, "publisher" | "from_partner">,
): string | null {
  if (pack.from_partner) return `from ${pack.from_partner.name}`;
  return pack.publisher ?? null;
}

/** The draft to open for a subscription: its open proposal, else its subscribing or unsubscribing draft. */
export function draftLink(sub: PackSubscription): { id: string; label: string } | null {
  const proposal = sub.proposal?.draft;
  if (proposal && proposal.status === "open") return { id: proposal.id, label: "Review the update" };
  if (sub.draft && sub.draft.status === "open") {
    return {
      id: sub.draft.id,
      label: sub.status === "unsubscribing" ? "Review the removal" : "Review the draft",
    };
  }
  return null;
}

/** The packs a new subscription can pick: installable ones the tenant does not subscribe to yet. */
export function subscribablePacks(
  packs: LibraryPackSummary[],
  subs: PackSubscription[],
): LibraryPackSummary[] {
  const taken = new Set(subs.filter((s) => s.status !== "ended").map((s) => s.pack));
  return packs.filter((p) => p.latest !== null && !taken.has(p.id));
}

/** What a run of "look for updates" did, in a sentence. */
export function proposalSummary(outcomes: ProposalOutcome[]): string {
  const made = outcomes.filter((o) => o.outcome === "proposed");
  if (made.length) {
    return `Proposed: ${made.map((o) => `${o.pack} ${o.version}`).join(", ")}. Review the drafts before publishing.`;
  }
  if (outcomes.some((o) => o.outcome === "open_proposal")) {
    return "An update proposal is open already: publish or discard it first.";
  }
  return "Every subscribed pack is up to date.";
}
