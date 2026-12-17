import { describe, expect, it } from "vitest";
import { addNodeHref, canHoldTeam, parseDraftLink, pickOpenDraft } from "./add-node";
import type { ConfigDraft } from "./api-types";

function draft(id: string, status: ConfigDraft["status"]): ConfigDraft {
  return { id, status } as ConfigDraft;
}

describe("the Tree page's Add a team shortcut", () => {
  it("opens the most recently changed open draft, or none so a new one is started", () => {
    expect(pickOpenDraft([draft("d-3", "published"), draft("d-2", "open"), draft("d-1", "open")])?.id).toBe(
      "d-2",
    );
    expect(pickOpenDraft([draft("d-1", "discarded")])).toBeNull();
    expect(pickOpenDraft([])).toBeNull();
  });

  it("targets the draft's Tree tab with the add panel for a team under the chosen parent", () => {
    const href = addNodeHref("8f1c d", "opco-nl");
    expect(href).toBe("/config/drafts/8f1c%20d?tab=tree&add=opco-nl&kind=team");
    const query = Object.fromEntries(new URL(href, "https://tempa.example.com").searchParams);
    expect(parseDraftLink(query)).toEqual({ tab: "tree", add: { parent: "opco-nl", kind: "team" } });
  });

  it("is offered under nodes that may hold a team only", () => {
    expect(["tenant", "opco", "dept"].every(canHoldTeam)).toBe(true);
    expect(canHoldTeam("team")).toBe(false);
    expect(canHoldTeam("project")).toBe(false);
    expect(canHoldTeam("constructor")).toBe(false);
  });

  it("reads anything else in the query as the plain Tree tab", () => {
    expect(parseDraftLink({})).toEqual({ tab: "tree", add: null });
    expect(parseDraftLink({ tab: "diff" })).toEqual({ tab: "diff", add: null });
    expect(parseDraftLink({ tab: "preview", add: "opco-nl" })).toEqual({ tab: "preview", add: null });
    expect(parseDraftLink({ tab: "files", add: "opco-nl" })).toEqual({ tab: "files", add: null });
    expect(parseDraftLink({ tab: "tree", add: "Not An Id" })).toEqual({ tab: "tree", add: null });
    expect(parseDraftLink({ tab: "tree", add: "opco-nl", kind: "tenant" })).toEqual({
      tab: "tree",
      add: { parent: "opco-nl", kind: null },
    });
    expect(parseDraftLink({ tab: ["tree", "files"], add: "x" })).toEqual({
      tab: "tree",
      add: { parent: "x", kind: null },
    });
  });
});
