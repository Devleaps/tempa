// The trail of every session in the CLI (docs/telemetry.md "Decision trail"): the hooks note, the worker reads,
// redacts, queues and uploads, and a part leaves the queue only when the server confirmed it. Synthetic transcripts;
// secrets are built from pieces, so no scanner takes the source for a leak.
import { createHash } from "node:crypto";
import {
  appendFileSync,
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  statSync,
  truncateSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import { setImmediate } from "node:timers/promises";
import { afterEach, describe, expect, it } from "vitest";

import { saveCredentials, loadCredentials } from "../src/credentials.js";
import type { Profile } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { CLAUDE_CODE_HOOK, handleHook } from "../src/hook/handler.js";
import { parseCopilotPayload } from "../src/harness/copilot.js";
import { syncProfile, repoContext } from "../src/sync.js";
import { trailCheck } from "../src/trail/doctor.js";
import { noticeSession } from "../src/trail/notice.js";
import { PART_BYTES } from "../src/trail/read.js";
import {
  MAX_PART_AGE_MS,
  SESSION_MAX_AGE_MS,
  addNotice,
  dropped,
  enforceLimits,
  notices,
  readSessionFile,
  sessions,
  takeLock,
  waiting,
} from "../src/trail/store.js";
import { work } from "../src/trail/worker.js";
import type { FakeRequest } from "./helpers.js";
import { FakeControlPlane, expectMode, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const TOKEN = "gh" + "p_" + "aB3dE5gH7j".repeat(4);
const PLAIN = "an-ordinary-looking-value";
const DAY = 86_400_000;

type Body = Record<string, unknown> & { seq: number; kind: string; session_id: string; transcript?: string };

/** What tempa-api does with a part: stored once, never overwritten. */
class Server {
  parts = new Map<string, Body>();
  answers: ((body: Body) => { status: number; json: unknown } | undefined)[] = [];
  posts = 0;

  handle(req: FakeRequest): { status: number; json: unknown } {
    this.posts += 1;
    const body = JSON.parse(req.body) as Body;
    const special = this.answers[0]?.(body);
    if (special) return special;
    const key = `${body.session_id} ${body.seq}`;
    const there = this.parts.get(key);
    const same =
      there?.kind === body.kind && there.transcript === body.transcript && there.reason === body.reason;
    if (there && !body.replaces && !same) {
      const last_seq = Math.max(...this.of(body.session_id).map((p) => p.seq));
      return { status: 409, json: { detail: "taken", code: "seq_conflict", last_seq } };
    }
    if (!there) this.parts.set(key, body);
    return { status: there ? 200 : 201, json: { session_id: body.session_id, seq: body.seq } };
  }

  of(session: string): Body[] {
    return [...this.parts.values()].filter((p) => p.session_id === session).sort((a, b) => a.seq - b.seq);
  }

  /** Like the API's: complete only with an end as the last part and nothing missing. */
  status(session: string): string {
    const parts = this.of(session);
    const last = parts.at(-1);
    if (parts.some((p) => p.kind === "gap") || (last && last.seq !== parts.length)) return "incomplete";
    return last?.kind === "end" ? "complete" : "in_progress";
  }

  said(session: string): string[] {
    return this.of(session).flatMap((p) =>
      (p.transcript ?? "")
        .split("\n")
        .filter(Boolean)
        .map((line) => (JSON.parse(line) as { text: string }).text),
    );
  }
}

function setup() {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const server = new Server();
  let on = true;
  let version = 1;
  const profile = (): Partial<Profile> => {
    const why = { node: "devleaps.team-platform", mode: "open" as const, version: "v1" };
    const base = makeProfile(ctx.clock.now);
    return { version: `v${version}`, settings: { ...base.settings, decision_trail: { value: on, why } } };
  };
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, profile()) });
  cp.extra["POST /v1/heartbeat"] = () => ({ json: {} });
  cp.extra["POST /v1/session-trails"] = (req) => server.handle(req);
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir("tempa-shop-"), { origin: "https://github.com/Devleaps/shop.git" });
  const transcript = join(tempDir(), "projects", "shop", "sess-1.jsonl");
  mkdirSync(dirname(transcript), { recursive: true });

  const line = (text: string, more: Record<string, unknown> = {}) =>
    `${JSON.stringify({ type: "user", timestamp: new Date(ctx.clock.now).toISOString(), text, ...more })}\n`;
  const t = {
    ctx,
    cp,
    server,
    repo,
    transcript,
    line,
    write: (text: string, path = transcript) => {
      mkdirSync(dirname(path), { recursive: true });
      appendFileSync(path, line(text));
    },
    /** One Claude Code hook event, through the real handler. */
    hook: async (event: string, more: Partial<HookPayload> = {}) => {
      ctx.clock.now += 1000;
      const payload = {
        hook_event_name: event,
        session_id: "sess-1",
        cwd: repo,
        transcript_path: transcript,
        ...more,
      };
      return handleHook(ctx, payload, CLAUDE_CODE_HOOK);
    },
    start: (source = "startup", more: Partial<HookPayload> = {}) =>
      t.hook("SessionStart", { source, ...more }),
    turn: async (text: string) => {
      await t.hook("UserPromptSubmit", { prompt: text });
      t.write(text);
      await t.hook("Stop");
    },
    work: () => work(ctx, 0),
    later: (ms: number) => {
      ctx.clock.now += ms;
    },
    setTrail: async (value: boolean) => {
      on = value;
      version += 1;
      await syncProfile(ctx, repoContext(repo), { maxAgeMs: 0 });
    },
    offline: (value: boolean) => {
      server.answers = value ? [() => ({ status: 503, json: { detail: "down" } })] : [];
    },
    /** Every file the trail keeps on this machine. */
    files: () => walk(join(ctx.tempaHome, "trails")),
  };
  return t;
}

const readJson = (path: string) => JSON.parse(readFileSync(path, "utf8")) as unknown;

function walk(dir: string): string[] {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory() ? walk(join(dir, entry.name)) : [join(dir, entry.name)],
  );
}

// These tests spawn git and write files synchronously, so without a pause the worker never reads what vitest answers
// it. Once the whole file takes over 60 s (a slow Windows runner) vitest then fails the run, with every test green.
afterEach(async () => {
  await setImmediate();
});

describe("every session", () => {
  it("has a trail after each turn, without a pull request, and is complete at its end", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    expect(t.server.posts).toBe(0); // the hook only notes; the upload is the worker's
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one"]);
    expect(t.server.status("sess-1")).toBe("in_progress");
    await t.turn("two");
    await t.hook("SessionEnd", { reason: "logout" });
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one", "two"]);
    expect(t.server.status("sess-1")).toBe("complete");
    const [first] = t.server.of("sess-1");
    expect(first).toMatchObject({
      repo: "https://github.com/Devleaps/shop.git",
      harness: "claude-code",
      profile_version: "v1",
      kind: "content",
    });
    expect(t.server.of("sess-1").at(-1)).toMatchObject({ kind: "end", reason: "logout" });
    expect(waiting(t.ctx).parts).toBe(0);
    expect(notices(t.ctx)).toEqual([]);
  });

  it("goes on in the same trail when it is resumed, also after its context was compacted", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.hook("SessionEnd");
    await t.work();
    await t.start("resume");
    await t.turn("two");
    await t.start("compact");
    await t.turn("three");
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one", "two", "three"]);
    expect(t.server.status("sess-1")).toBe("complete");
  });

  it("that was opened and closed without a turn leaves nothing", async () => {
    const t = setup();
    await t.start();
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.posts).toBe(0);
  });

  it("includes the work of its subagents, from the hook and from the files next to the transcript", async () => {
    const t = setup();
    const dir = join(t.transcript.replace(/\.jsonl$/, ""), "subagents");
    await t.start();
    await t.hook("UserPromptSubmit", { prompt: "go" });
    t.write("grep in a subagent", join(dir, "agent-a1.jsonl"));
    await t.hook("SubagentStop", {
      agent_id: "a1",
      agent_type: "Explore",
      agent_transcript_path: join(dir, "agent-a1.jsonl"),
    });
    t.write("a subagent whose hook never came", join(dir, "agent-b2.jsonl"));
    t.write("the answer");
    await t.hook("Stop");
    await t.hook("SessionEnd");
    await t.work();
    const by = Object.fromEntries(
      t.server
        .of("sess-1")
        .filter((p) => p.kind === "content")
        .map((p) => [JSON.parse(p.transcript as string).text as string, [p.agent_id, p.agent_type]]),
    );
    expect(by).toEqual({
      "grep in a subagent": ["a1", "Explore"],
      "a subagent whose hook never came": ["b2", undefined],
      "the answer": [undefined, undefined],
    });
    expect(t.server.status("sess-1")).toBe("complete");
  });

  it("that the harness left without an end is read to where it stopped by a later session", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.work();
    t.write("written, and then the harness was killed");
    t.later(13 * 3_600_000);
    await t.start("startup", { session_id: "sess-2", transcript_path: join(tempDir(), "sess-2.jsonl") });
    await t.work();
    expect(t.server.said("sess-1")).toHaveLength(2);
    expect(t.server.status("sess-1")).toBe("in_progress"); // nothing proves it ended
  });
});

describe("Copilot CLI", () => {
  const main = "5c0b7f0e-2a51-4d1c-9a57-0f3d4be2c1a8";

  function copilot() {
    const t = setup();
    const path = join(tempDir(), "session-state", main, "events.jsonl");
    /** The recorded payload of an event, with this test's folder and transcript. */
    const event = async (name: string, event: string) => {
      const raw = JSON.parse(
        readFileSync(new URL(`./fixtures/copilot/${name}.json`, import.meta.url), "utf8"),
      ) as Record<string, unknown>;
      const own = { ...raw, cwd: t.repo, ...("transcriptPath" in raw ? { transcriptPath: path } : {}) };
      const { hook } = parseCopilotPayload(JSON.stringify(own), { event });
      t.ctx.clock.now += 1000;
      await handleHook(t.ctx, hook, { ...CLAUDE_CODE_HOOK, harness: "copilot" });
    };
    return { ...t, path, event };
  }

  it("remembers the transcript's path for the session's end, where the final answer is", async () => {
    const t = copilot();
    await t.event("session-start", "sessionStart");
    t.write("the question", t.path);
    await t.event("agent-stop", "agentStop");
    await t.work();
    t.write("the final answer, written after agentStop", t.path);
    await t.event("session-end", "sessionEnd");
    await t.work();
    expect(t.server.said(main)).toEqual(["the question", "the final answer, written after agentStop"]);
    expect(t.server.status(main)).toBe("complete");
    expect(t.server.of(main)[0]?.harness).toBe("copilot");
  });

  it("puts what a subagent's own agentStop says under the session, never under the subagent's id", async () => {
    const t = copilot();
    await t.event("session-start", "sessionStart");
    t.write("a record of the subagent", t.path);
    await t.event("agent-stop-subagent", "agentStop");
    await t.work();
    expect(sessions(t.ctx).map((s) => s.session_id)).toEqual([main]);
    expect(t.server.said(main)).toEqual(["a record of the subagent"]);
  });

  it("captures only what came later when the trail was turned on halfway, though the path was unknown", async () => {
    const t = copilot();
    await t.setTrail(true);
    t.write("before", t.path);
    t.later(5000);
    await t.event("user-prompt-submitted", "userPromptSubmitted");
    // The recorded prompt event names no transcript.
    t.later(5000);
    t.write("after", t.path);
    await t.event("agent-stop", "agentStop");
    await t.work();
    expect(t.server.said(main)).toEqual(["after"]);
    expect(t.server.of(main)[0]).toMatchObject({ kind: "gap", reason: "before_capture" });
  });
});

describe("the upload", () => {
  it("that failed is delivered later, by another session, once and in order", async () => {
    const t = setup();
    await t.start();
    t.offline(true);
    await t.turn("one");
    await t.work();
    await t.turn("two");
    await t.work();
    await t.hook("SessionEnd");
    await t.work();
    expect(waiting(t.ctx).parts).toBe(3);
    t.offline(false);
    t.later(20 * 60_000);
    const order: number[] = [];
    t.server.answers = [
      (body) => {
        if (body.session_id === "sess-1") order.push(body.seq);
        return undefined;
      },
    ];
    const spawned: string[][] = [];
    t.ctx.runtime = { node: process.execPath, cli: "tempa.js" };
    noticeSession(
      t.ctx,
      {
        payload: { hook_event_name: "SessionStart", session_id: "sess-2", cwd: t.repo, source: "startup" },
        harness: "claude-code",
        repo: repoContext(t.repo),
        profile: undefined,
        login: undefined,
      },
      (_command, args) => spawned.push(args),
    );
    expect(spawned[0]?.slice(-2)).toEqual(["trail", "upload"]); // a later session starts the worker
    await t.work();
    expect(order).toEqual([1, 2, 3]);
    expect(t.server.said("sess-1")).toEqual(["one", "two"]);
    expect(t.server.status("sess-1")).toBe("complete");
    expect(waiting(t.ctx).parts).toBe(0);
  });

  it("waits longer after each failure, and not at all once it works", async () => {
    const t = setup();
    await t.start();
    t.offline(true);
    await t.turn("one");
    await t.work();
    expect(t.server.posts).toBe(1);
    await t.turn("two");
    await t.work();
    expect(t.server.posts).toBe(1); // within the first minute
    t.later(61_000);
    await t.work();
    t.later(61_000);
    await t.work();
    expect(t.server.posts).toBe(2); // the second pause is longer
    t.later(120_000);
    t.offline(false);
    await t.work();
    await t.turn("three");
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one", "two", "three"]);
  });

  /** Sessions with a finished turn each, in the order the worker takes them. */
  async function turns(t: ReturnType<typeof setup>, count: number): Promise<string[]> {
    for (let i = 1; i <= count; i += 1) {
      const own = {
        session_id: `many-${i}`,
        transcript_path: join(dirname(t.transcript), `many-${i}.jsonl`),
      };
      await t.start("startup", own);
      t.write(`turn of many-${i}`, own.transcript_path);
      await t.hook("Stop", own);
    }
    const file = (id: string) => createHash("sha256").update(id).digest("hex");
    return Array.from({ length: count }, (_, i) => `many-${i + 1}`).sort((a, b) =>
      file(a) < file(b) ? -1 : 1,
    );
  }

  it.each([
    ["a server error", { status: 500, json: {} }],
    ["an answer that confirms nothing", { status: 200, json: { ok: true } }],
    ["numbers that conflict", { status: 409, json: { code: "seq_conflict", last_seq: 0 } }],
    ["a conflict without a code", { status: 409, json: { detail: "no config" } }],
  ])("a session that keeps failing with %s does not hold up the ones after it", async (_, answer) => {
    const t = setup();
    const [poisoned, healthy] = (await turns(t, 2)) as [string, string];
    let tries = 0;
    t.server.answers = [
      (body) => {
        if (body.session_id !== poisoned) return undefined;
        tries += 1;
        return answer;
      },
    ];
    await t.work();
    expect(t.server.said(healthy)).toEqual([`turn of ${healthy}`]);
    expect(tries).toBe(1);
    await t.work();
    expect(tries).toBe(1); // its own pause holds
    t.later(61_000);
    await t.work();
    t.later(61_000);
    await t.work();
    expect(tries).toBe(2); // and grows
    t.server.answers = [];
    t.later(20 * 60_000);
    await t.work();
    expect(t.server.said(poisoned)).toEqual([`turn of ${poisoned}`]);
    expect(readJson(join(t.ctx.tempaHome, "trails", "upload.json"))).toEqual({});
  });

  it("many sessions that keep failing hold up the others for one pause, and a server that is down gets few requests", async () => {
    const t = setup();
    const order = await turns(t, 8);
    const healthy = order.at(-1) as string;
    t.server.answers = [(body) => (body.session_id === healthy ? undefined : { status: 500, json: {} })];
    await t.work();
    expect(t.server.posts).toBe(3);
    await t.work();
    expect(t.server.posts).toBe(3);
    for (let i = 0; i < 2; i += 1) {
      t.later(16 * 60_000);
      await t.work();
    }
    expect(t.server.said(healthy)).toEqual([`turn of ${healthy}`]);
  });

  it.each([
    ["429", 429, {}],
    ["401", 401, {}],
    ["503 that says when to come back", 503, { "retry-after": "120" }],
    ["404 of a control plane without session trails", 404, {}],
  ])("a %s is about the login: no other session is tried", async (_, status, headers) => {
    const t = setup();
    await turns(t, 3);
    const tried = new Set<string>();
    t.cp.extra["POST /v1/session-trails"] = (req) => {
      tried.add((JSON.parse(req.body) as Body).session_id);
      return { status, json: { detail: "no" }, headers };
    };
    await t.work();
    await t.work();
    expect(tried.size).toBe(1);
  });

  it("whose confirmation got lost is sent again and stored once", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    // Stored, but the answer never arrives.
    t.server.answers = [
      (body) => {
        t.server.answers = [];
        t.server.parts.set(`${body.session_id} ${body.seq}`, body);
        return { status: 502, json: {} };
      },
    ];
    await t.work();
    expect(waiting(t.ctx).parts).toBe(1);
    t.later(61_000);
    await t.work();
    expect(waiting(t.ctx).parts).toBe(0);
    expect(t.server.said("sess-1")).toEqual(["one"]);
  });

  it("keeps a part when the answer does not confirm that part", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    t.server.answers = [() => ({ status: 200, json: { ok: true } })];
    await t.work();
    expect(waiting(t.ctx).parts).toBe(1);
  });

  it("to a control plane without session trails keeps the parts, and doctor says why", async () => {
    const t = setup();
    delete t.cp.extra["POST /v1/session-trails"];
    await t.start();
    await t.turn("one");
    await t.work();
    expect(waiting(t.ctx).parts).toBe(1);
    expect(trailCheck(t.ctx, true)).toMatchObject({ status: "pass" });
    expect(trailCheck(t.ctx, true)?.detail).toContain("does not support session trails yet");
    t.cp.extra["POST /v1/session-trails"] = (req) => t.server.handle(req);
    t.later(20 * 60_000);
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one"]);
  });

  it("goes on after the server's last part when this machine lost its count", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.turn("two");
    await t.work();
    rmSync(join(t.ctx.tempaHome, "trails"), { recursive: true });
    await t.start("resume");
    await t.turn("three");
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one", "two", "three"]);
    expect(t.server.of("sess-1").map((p) => p.seq)).toEqual(t.server.of("sess-1").map((_, i) => i + 1));
    expect(t.server.status("sess-1")).toBe("incomplete"); // what came before is not proven to be all there
  });

  it("is never made with another person's login", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    t.offline(true);
    await t.work();
    t.offline(false);
    t.later(20 * 60_000);
    const mine = loadCredentials(t.ctx);
    if (!mine) throw new Error("no login");
    const posts = t.server.posts;
    saveCredentials(t.ctx, { ...mine, user: { id: "someone-else", email: "other@example.com" } });
    await t.work();
    expect(t.server.posts).toBe(posts);
    saveCredentials(t.ctx, mine);
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one"]);
  });
});

describe("what is lost is a gap", () => {
  it("when the queue is too big or a part too old: the oldest content goes, its number stays", async () => {
    const t = setup();
    await t.start();
    t.offline(true);
    for (const text of ["one", "two", "three"]) {
      await t.turn(text);
      await t.work();
    }
    enforceLimits(t.ctx, waiting(t.ctx).bytes - 1);
    expect(dropped(t.ctx).map((d) => d.reason)).toEqual(["queue_size"]);
    expect(trailCheck(t.ctx, true)).toMatchObject({ status: "warn" });
    expect(trailCheck(t.ctx, true)?.detail).toMatch(/3 part\(s\).*1 part\(s\) were dropped.*queue_size/);
    t.offline(false);
    t.later(20 * 60_000);
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.of("sess-1").map((p) => [p.seq, p.kind, p.reason])).toEqual([
      [1, "gap", "queue_size"],
      [2, "content", undefined],
      [3, "content", undefined],
      [4, "end", "other"],
    ]);
    expect(t.server.of("sess-1")[0]?.lost_entries).toBe(1);
    expect(t.server.status("sess-1")).toBe("incomplete");

    await t.start("resume");
    t.offline(true);
    await t.turn("four");
    await t.work();
    const before = dropped(t.ctx).length;
    t.later(29 * DAY);
    await t.work();
    expect(dropped(t.ctx).length).toBe(before); // "four" still waits
    t.later(2 * DAY);
    await t.work();
    expect(dropped(t.ctx).at(-1)?.reason).toBe("queue_age");
    t.later(29 * DAY);
    expect(trailCheck(t.ctx, true)?.detail).toContain("queue_age"); // from the day it was dropped
    expect(SESSION_MAX_AGE_MS).toBeGreaterThan(MAX_PART_AGE_MS); // else its session goes first, without a gap
  });

  it("when the session's own transcript was never readable though a subagent's was", async () => {
    const t = setup();
    const agent = join(t.transcript.replace(/\.jsonl$/, ""), "subagents", "agent-a1.jsonl");
    await t.start();
    t.write("a subagent", agent);
    await t.hook("SubagentStop", { agent_id: "a1", agent_transcript_path: agent });
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["a subagent"]);
    expect(t.server.of("sess-1").map((p) => p.reason ?? p.kind)).toEqual([
      "content",
      "transcript_missing",
      "other",
    ]);
    expect(t.server.status("sess-1")).toBe("incomplete");
  });

  it("when a subagent's transcript that its hook named is not there", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.hook("SubagentStop", {
      agent_id: "a1",
      agent_transcript_path: join(tempDir(), "agent-a1.jsonl"),
    });
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.status("sess-1")).toBe("incomplete");
  });

  it("when the transcript cannot be read any more at the end", async () => {
    if (process.platform === "win32" || process.getuid?.() === 0) return;
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.work();
    t.write("two");
    chmodSync(t.transcript, 0o000);
    await t.hook("SessionEnd");
    await t.work();
    chmodSync(t.transcript, 0o600);
    expect(t.server.of("sess-1").map((p) => p.reason ?? p.kind)).toEqual([
      "content",
      "transcript_missing",
      "other",
    ]);
  });

  it("when a line is longer than a part may be", async () => {
    const t = setup();
    await t.start();
    t.write("before");
    t.write("x".repeat(PART_BYTES + 10));
    t.write("after");
    await t.hook("Stop");
    await t.work();
    expect(t.server.of("sess-1").map((p) => p.reason ?? p.kind)).toEqual([
      "content",
      "line_too_long",
      "content",
    ]);
    expect(t.server.said("sess-1")).toEqual(["before", "after"]);
  });

  it("when another file is in the transcript's place, or it was cut off", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.work();
    writeFileSync(t.transcript, t.line("another file") + t.line("that is longer than the first one was"));
    await t.hook("Stop");
    await t.work();
    truncateSync(t.transcript, t.line("another file").length);
    await t.hook("Stop");
    await t.work();
    const reasons = t.server.of("sess-1").flatMap((p) => (p.reason ? [p.reason] : []));
    expect(reasons).toEqual(["transcript_replaced", "transcript_replaced"]);
    expect(t.server.said("sess-1")).toContain("that is longer than the first one was");
  });

  it("when the server refuses a part for good", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    t.server.answers = [
      (body) => (body.kind === "content" ? { status: 413, json: { detail: "too big" } } : undefined),
    ];
    await t.work();
    expect(t.server.of("sess-1")).toMatchObject([{ seq: 1, kind: "gap", reason: "refused" }]);
  });
});

describe("lines written after the session's end", () => {
  it("are captured by the next worker, and the trail ends again after them", async () => {
    const t = setup();
    const agent = join(t.transcript.replace(/\.jsonl$/, ""), "subagents", "agent-late.jsonl");
    await t.start();
    await t.turn("one");
    await t.hook("SessionEnd", { reason: "logout" });
    await t.work();
    expect(t.server.status("sess-1")).toBe("complete");
    const posts = t.server.posts;
    await t.work();
    expect(t.server.posts).toBe(posts); // nothing new: no second end
    t.write("late");
    t.write("a late subagent", agent);
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one", "late", "a late subagent"]);
    expect(t.server.of("sess-1").map((p) => p.reason ?? p.kind)).toEqual([
      "content",
      "logout",
      "content",
      "content",
      "logout",
    ]);
    expect(t.server.status("sess-1")).toBe("complete");
  });

  it("that are cut off are looked at again without a new part each time", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.hook("SubagentStop", {
      agent_id: "a1",
      agent_transcript_path: join(tempDir(), "agent-a1.jsonl"),
    });
    appendFileSync(t.transcript, t.line("late").slice(0, 20));
    await t.hook("SessionEnd");
    await t.work();
    const posts = t.server.posts;
    await t.work();
    await t.work();
    expect(t.server.posts).toBe(posts);
    expect(t.server.status("sess-1")).toBe("in_progress");
  });

  it("stay out when the trail was turned off since", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.hook("SessionEnd");
    await t.work();
    await t.setTrail(false);
    t.write("late");
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one"]);
  });

  it("are no end for a session that was resumed and still runs", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.hook("SessionEnd");
    await t.work();
    await t.start("resume");
    await t.work();
    t.write("in the middle of a turn");
    await t.work();
    expect(t.server.of("sess-1").map((p) => p.kind)).toEqual(["content", "end"]);
    await t.hook("Stop");
    await t.work();
    expect(t.server.status("sess-1")).toBe("in_progress");
  });
});

describe("a line that is still being written", () => {
  it("waits for its newline, and a cut-off last line never ends the session", async () => {
    const t = setup();
    await t.start();
    const whole = t.line("the second");
    writeFileSync(t.transcript, t.line("the first") + whole.slice(0, 20));
    await t.hook("Stop");
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["the first"]);
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.status("sess-1")).toBe("in_progress");
    appendFileSync(t.transcript, whole.slice(20, -1)); // whole now, still without a newline
    await t.start("resume");
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["the first", "the second"]);
    expect(t.server.status("sess-1")).toBe("complete");
  });

  it("splits a long transcript into parts without losing a line", async () => {
    const t = setup();
    await t.start();
    const texts = Array.from({ length: 30 }, (_, i) => `${i} ${"é".repeat(150_000)}`);
    writeFileSync(t.transcript, texts.map((text) => t.line(text)).join(""));
    await t.hook("Stop");
    await t.work();
    expect(t.server.of("sess-1").length).toBeGreaterThan(2);
    expect(t.server.said("sess-1")).toEqual(texts);
  });
});

describe("privacy", () => {
  it("with the setting off nothing is noted, queued or sent", async () => {
    const t = setup();
    await t.setTrail(false);
    await t.start();
    await t.turn("one");
    await t.hook("SessionEnd");
    await t.work();
    expect(t.server.posts).toBe(0);
    expect(notices(t.ctx)).toEqual([]);
    expect(sessions(t.ctx)).toEqual([]);
    expect(trailCheck(t.ctx, false)).toBeUndefined();
  });

  it("the session summary says that whole sessions are kept, only where they are", async () => {
    const t = setup();
    expect(JSON.stringify(await t.start())).toContain("with or without a pull request");
    await t.setTrail(false);
    expect(JSON.stringify(await t.start())).not.toContain("Decision trail");
  });

  it("what was written before it was on, or while it was off, stays out and is a gap", async () => {
    const t = setup();
    await t.setTrail(false);
    await t.start();
    await t.turn("before");
    await t.setTrail(true);
    await t.turn("first");
    await t.setTrail(false);
    await t.turn("while off");
    await t.setTrail(true);
    await t.turn("last");
    await t.work(); // all of it at once: the worker still keeps the off part out
    expect(t.server.said("sess-1")).toEqual(["first", "last"]);
    expect(t.server.of("sess-1").map((p) => p.reason ?? p.kind)).toEqual([
      "before_capture",
      "content",
      "turned_off",
      "content",
    ]);
  });

  it("nothing is read when the setting was turned off between the turn and the worker", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.setTrail(false);
    await t.work();
    expect(t.server.posts).toBe(0);
    expect(waiting(t.ctx).parts).toBe(0);
  });

  it("content the server refuses because the trail is off leaves this machine's queue", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    t.server.answers = [() => ({ status: 409, json: { detail: "off", code: "trail_off" } })];
    await t.work();
    expect(waiting(t.ctx).parts).toBe(0);
    expect(dropped(t.ctx).map((d) => d.reason)).toEqual(["turned_off"]);
  });

  it("a secret is in no file on this machine and in no upload; its files are the person's own", async () => {
    const t = setup();
    await t.start();
    t.offline(true);
    const use = { type: "tool_use", id: "t1", name: "Read", input: { file_path: "/repo/.env" } };
    appendFileSync(t.transcript, t.line(`token ${TOKEN}`) + t.line("x", { message: { content: [use] } }));
    await t.hook("Stop");
    await t.work();
    // The secrets file's contents come in a later part than the call that read it.
    const result = { type: "tool_result", tool_use_id: "t1", content: PLAIN };
    appendFileSync(t.transcript, t.line("y", { message: { content: [result] }, toolUseResult: PLAIN }));
    await t.hook("Stop");
    await t.work();
    const kept = t.files();
    expect(waiting(t.ctx).parts).toBe(2);
    for (const file of kept) {
      const text = readFileSync(file, "utf8");
      expect(text).not.toContain(TOKEN);
      expect(text).not.toContain(PLAIN);
      expectMode(file, 0o600);
      expectMode(dirname(file), 0o700);
    }
    t.offline(false);
    t.later(20 * 60_000);
    await t.work();
    const sent = JSON.stringify(t.server.of("sess-1"));
    expect(sent).not.toContain(TOKEN);
    expect(sent).not.toContain(PLAIN);
    expect(sent).toContain("[REDACTED:github_token]");
    expect(sent).toContain("[REDACTED:secrets_file]");
  });

  it("a transcript that is not in lines (the Gemini CLI's) is not captured", async () => {
    const t = setup();
    const path = join(tempDir(), "chat.json");
    writeFileSync(path, "{}");
    await t.start("startup", { transcript_path: path });
    await t.hook("Stop", { transcript_path: path });
    expect(notices(t.ctx)).toEqual([]);
  });
});

describe("races and crashes", () => {
  it("two workers at once: one works, every part is stored once", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    await t.turn("two");
    await Promise.all([t.work(), t.work(), t.work()]);
    expect(t.server.said("sess-1")).toEqual(["one", "two"]);
    expect(t.server.posts).toBe(t.server.of("sess-1").length);
  });

  it("takes over from a worker that is gone, never from one that is alive", () => {
    const t = setup();
    const first = takeLock(t.ctx);
    expect(first?.held()).toBe(true);
    expect(takeLock(t.ctx)).toBeUndefined();
    first?.release();
    const second = takeLock(t.ctx);
    expect(second?.held()).toBe(true);
    expect(first?.held()).toBe(false);
    // A process that does not run any more.
    const [name] = readdirSync(join(t.ctx.tempaHome, "trails")).filter((n) => n.startsWith("worker."));
    writeFileSync(join(t.ctx.tempaHome, "trails", name as string), JSON.stringify({ pid: 2 ** 30 }));
    const third = takeLock(t.ctx);
    expect(third?.held()).toBe(true);
    expect(second?.held()).toBe(false);
    second?.release(); // late: must not free the third's
    expect(takeLock(t.ctx)).toBeUndefined();
  });

  it("a crash between writing a part and counting it: the lines are read again under the same number", async () => {
    const t = setup();
    await t.start();
    t.offline(true);
    await t.turn("one");
    await t.work();
    const state = readSessionFile(t.ctx, "sess-1");
    await t.turn("two");
    await t.work();
    // Back to the state before "two" was counted; its part is still there, and so is the notice.
    if (!state) throw new Error("no session");
    const [file] = t.files().filter((f) => f.includes("sessions"));
    writeFileSync(file as string, JSON.stringify(state));
    t.write("written since");
    await t.hook("Stop");
    t.offline(false);
    t.later(20 * 60_000);
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["one", "two", "written since"]);
    expect(t.server.of("sess-1").map((p) => p.seq)).toEqual([1, 2]);
    expect(waiting(t.ctx).parts).toBe(0);
  });

  it("parallel sessions keep their own numbers", async () => {
    const t = setup();
    const other = join(dirname(t.transcript), "sess-2.jsonl");
    await t.start();
    await t.start("startup", { session_id: "sess-2", transcript_path: other });
    t.write("a");
    t.write("b", other);
    await Promise.all([t.hook("Stop"), t.hook("Stop", { session_id: "sess-2", transcript_path: other })]);
    await t.work();
    expect(t.server.said("sess-1")).toEqual(["a"]);
    expect(t.server.said("sess-2")).toEqual(["b"]);
    expect(t.server.of("sess-2")[0]?.seq).toBe(1);
  });

  it("a tool call notes nothing and waits for nothing of the trail", async () => {
    const t = setup();
    await t.start();
    await t.work();
    const before = t.files().map((file) => [file, statSync(file).mtimeMs]);
    const call = { tool_name: "Read", tool_input: { file_path: join(t.repo, "a.txt") }, tool_use_id: "t1" };
    await t.hook("PreToolUse", call);
    await t.hook("PostToolUse", { ...call, tool_response: "x" });
    expect(t.files().map((file) => [file, statSync(file).mtimeMs])).toEqual(before);
    expect(t.server.posts).toBe(0);
  });

  it("a hook answers the same when nothing can be written, and nothing is thrown", async () => {
    const t = setup();
    await t.start();
    const dir = join(t.ctx.tempaHome, "trails");
    rmSync(dir, { recursive: true, force: true });
    writeFileSync(dir, "not a directory");
    t.write("one");
    await expect(t.hook("Stop")).resolves.toBeUndefined();
    await expect(t.hook("SessionEnd")).resolves.toBeUndefined();
    await expect(t.hook("SubagentStop", { agent_id: "a", agent_transcript_path: "/x.jsonl" })).resolves.toBe(
      undefined,
    );
  });

  it("a notice that cannot be worked stays for the next worker, and does not hold up another session", async () => {
    const t = setup();
    await t.start();
    await t.turn("one");
    if (process.platform === "win32" || process.getuid?.() === 0) return;
    const parts = join(t.ctx.tempaHome, "trails", "parts");
    mkdirSync(parts, { recursive: true });
    chmodSync(parts, 0o500);
    await t.work();
    expect(notices(t.ctx).length).toBeGreaterThan(0);
    chmodSync(parts, 0o700);
    await t.work();
    expect(notices(t.ctx)).toEqual([]);
    expect(t.server.said("sess-1")).toEqual(["one"]);
  });

  it("noting a turn is a few small files, whatever the transcript's size", async () => {
    const t = setup();
    await t.start();
    writeFileSync(t.transcript, t.line("x".repeat(1000)).repeat(50_000)); // about 50 MB
    await t.hook("Stop");
    expect(t.files().every((file) => statSync(file).size < 4096)).toBe(true);
    addNotice(t.ctx, { ...(notices(t.ctx)[0]?.notice as Parameters<typeof addNotice>[1]) });
    expect(t.server.posts).toBe(0);
  });
});
