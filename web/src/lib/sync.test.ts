import { describe, expect, it } from "vitest";
import { hasQueued, outcomeTone, resultText, triggerText } from "./sync";

describe("config syncs (TEMPA-081)", () => {
  it("says who started a sync", () => {
    expect(triggerText({ trigger: "webhook", sender: "gitlab", actor: "webhook:gitlab" })).toBe(
      "webhook from GitLab",
    );
    expect(triggerText({ trigger: "manual", sender: null, actor: "owner@acme.example" })).toBe(
      "sync now by owner@acme.example",
    );
    expect(triggerText({ trigger: "catch_up", sender: null, actor: null })).toBe("catch-up");
  });

  it("says what came of it", () => {
    const base = { version: null, status: null, error: null, ref: null };
    expect(resultText({ ...base, outcome: "ingested", version: "a".repeat(40), status: "live" })).toBe(
      "aaaaaaaaaaaa (live)",
    );
    expect(resultText({ ...base, outcome: "error", error: "GitError: no access" })).toBe(
      "GitError: no access",
    );
    expect(resultText({ ...base, outcome: "ignored", ref: "refs/heads/dev" })).toBe(
      "a push to refs/heads/dev, not the source's branch",
    );
    expect(resultText({ ...base, outcome: "up_to_date" })).toBe("");
  });

  it("marks failures and runs in progress", () => {
    expect(outcomeTone("error")).toBe("err");
    expect(outcomeTone("ingested")).toBe("ok");
    expect(hasQueued([{ outcome: "ingested" }, { outcome: "queued" }])).toBe(true);
    expect(hasQueued([{ outcome: "ingested" }])).toBe(false);
  });
});
