import { describe, expect, it } from "vitest";
import type { LibraryPackSummary, PackSubscription } from "./api-types";
import { draftLink, proposalSummary, sourceLabel, statusText, subscribablePacks } from "./subscriptions";

function sub(overrides: Partial<PackSubscription> = {}): PackSubscription {
  return {
    id: "s1",
    pack: "web-basics",
    node: "team-platform",
    version: "1.0.0",
    status: "active",
    proposals: true,
    draft: null,
    proposal: null,
    created_by: "owner@acme.example",
    created_at: "2026-11-01T10:00:00+00:00",
    updated_at: "2026-11-01T10:00:00+00:00",
    name: "Web basics",
    publisher: "tempa",
    latest: "1.0.0",
    update_available: false,
    yanked: null,
    warning: null,
    ...overrides,
  };
}

function pack(id: string, latest: string | null): LibraryPackSummary {
  return {
    id,
    name: id,
    description: "",
    publisher: "tempa",
    visibility: "public",
    latest,
    updated_at: "2026-11-01T10:00:00+00:00",
    versions: [],
  };
}

describe("pack subscriptions", () => {
  it("says what a status means", () => {
    expect(statusText(sub({ status: "pending" }))).toBe("Waiting for its draft to go live.");
    expect(statusText(sub())).toBe("Up to date.");
    expect(statusText(sub({ update_available: true, latest: "1.1.0" }))).toBe(
      "Version 1.1.0 is out: Tempa proposes it shortly.",
    );
    expect(statusText(sub({ update_available: true, latest: "1.1.0", proposals: false }))).toBe(
      "Version 1.1.0 is out (proposals are off).",
    );
    const proposal = { version: "1.1.0", draft: { id: "d2", title: "Update", status: "open" as const } };
    expect(statusText(sub({ proposal }))).toBe("Update to 1.1.0 proposed.");
  });

  it("links the draft to review", () => {
    expect(draftLink(sub())).toBeNull();
    const draft = { id: "d1", title: "Subscribe", status: "open" as const };
    expect(draftLink(sub({ status: "pending", draft }))).toEqual({ id: "d1", label: "Review the draft" });
    expect(draftLink(sub({ status: "unsubscribing", draft }))?.label).toBe("Review the removal");
    const proposal = { version: "1.1.0", draft: { id: "d2", title: "Update", status: "open" as const } };
    expect(draftLink(sub({ proposal }))).toEqual({ id: "d2", label: "Review the update" });
  });

  it("offers installable packs not subscribed yet", () => {
    const packs = [pack("web-basics", "1.0.0"), pack("python-basics", "1.1.0"), pack("yanked", null)];
    expect(subscribablePacks(packs, [sub()]).map((p) => p.id)).toEqual(["python-basics"]);
    expect(subscribablePacks(packs, [sub({ status: "ended" })]).map((p) => p.id)).toEqual([
      "web-basics",
      "python-basics",
    ]);
  });

  it("summarises a run of update proposals", () => {
    const base = { subscription: "s1", pack: "web-basics", draft: "d2" };
    expect(proposalSummary([{ ...base, outcome: "proposed", version: "1.1.0" }])).toBe(
      "Proposed: web-basics 1.1.0. Review the drafts before publishing.",
    );
    expect(proposalSummary([{ ...base, outcome: "open_proposal", version: "1.1.0" }])).toMatch(
      /open already/,
    );
    expect(proposalSummary([{ ...base, outcome: "up_to_date", version: null }])).toBe(
      "Every subscribed pack is up to date.",
    );
  });

  it("labels a pack from the tenant's partner (TEMPA-169)", () => {
    const devleaps = { id: "devleaps", name: "Devleaps" };
    expect(sourceLabel(sub({ publisher: "devleaps", from_partner: devleaps }))).toBe("from Devleaps");
    expect(sourceLabel(sub({ publisher: "tempa", from_partner: null }))).toBe("tempa");
    expect(sourceLabel(sub({ publisher: null }))).toBeNull();
  });
});
