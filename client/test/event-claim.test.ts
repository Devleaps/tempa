// One answer per hook event however many of Tempa's hooks run it (TEMPA-145), and a run that lost the claim never
// answers "no objection" on a gate before the winner decided (#593).
import { readdirSync, utimesSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import type { HookOutput } from "../src/harness/adapter.js";
import { answerOnce } from "../src/hook/state.js";
import { testContext } from "./helpers.js";

const DENY = { decision: "deny", reason: "blocked" };

function later<T>(ms: number, value: T): Promise<T> {
  return new Promise((resolve) => setTimeout(() => resolve(value), ms));
}

describe("answerOnce", () => {
  it("lets a loser on a gate wait for the winner's answer and give the same one", async () => {
    const ctx = testContext();
    const once = { key: "k1", gate: true, lost: { decision: "allow" } };
    let runs = 0;
    const answer = () => {
      runs += 1;
      return later<HookOutput>(60, DENY);
    };
    const outs = await Promise.all([answerOnce(ctx, once, answer), answerOnce(ctx, once, answer)]);
    expect(outs).toEqual([DENY, DENY]);
    expect(runs).toBe(1);
  });

  it("gives a loser off the gate its no-objection answer at once", async () => {
    const ctx = testContext();
    const once = { key: "k2", gate: false, lost: {} };
    const winner = answerOnce(ctx, once, () => later<HookOutput>(60, { said: "context" }));
    expect(await answerOnce(ctx, once, () => Promise.resolve(DENY))).toEqual({});
    expect(await winner).toEqual({ said: "context" });
  });

  it("fails a loser closed when the winner failed", async () => {
    const ctx = testContext();
    const once = { key: "k3", gate: true, lost: undefined };
    await expect(answerOnce(ctx, once, () => Promise.reject(new Error("boom")))).rejects.toThrow("boom");
    await expect(answerOnce(ctx, once, () => Promise.resolve(undefined))).rejects.toThrow(
      "the Tempa hook that took this event failed: boom",
    );
  });

  it("fails a loser closed when no answer comes before its deadline", async () => {
    const ctx = testContext();
    const once = { key: "k4", gate: true, lost: undefined };
    void answerOnce(ctx, once, () => new Promise<HookOutput>(() => undefined));
    const t = Date.now();
    await expect(
      answerOnce({ ...ctx, deadlineAt: Date.now() + 80 }, once, () => Promise.resolve(DENY)),
    ).rejects.toThrow("did not answer in time");
    expect(Date.now() - t).toBeLessThan(1000);
  });

  it("answers every run when there is no key", async () => {
    const ctx = testContext();
    let runs = 0;
    const answer = () => {
      runs += 1;
      return Promise.resolve<HookOutput>(DENY);
    };
    const once = { key: undefined, gate: true, lost: undefined };
    await Promise.all([answerOnce(ctx, once, answer), answerOnce(ctx, once, answer)]);
    expect(runs).toBe(2);
  });

  it("never repeats an expired claim's answer for a new event with the same key", async () => {
    const ctx = testContext();
    const once = { key: "k5", gate: true, lost: undefined };
    expect(await answerOnce(ctx, once, () => Promise.resolve<HookOutput>(DENY))).toEqual(DENY);
    const dir = join(ctx.tempaHome, "sessions");
    const old = new Date(Date.now() - 60_000);
    for (const f of readdirSync(dir)) utimesSync(join(dir, f), old, old);
    expect(await answerOnce(ctx, once, () => Promise.resolve<HookOutput>(undefined))).toBeUndefined();
  });
});
