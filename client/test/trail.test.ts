// The decision trail in the CLI (#678): which tool calls queue an upload, the redaction before it leaves the
// laptop, and the background upload of the transcript per pull request. Secrets here are built from pieces, so
// no scanner takes the source for a leak.
import { execFileSync } from "node:child_process";
import { appendFileSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import type { Profile } from "../src/generated/index.js";
import { CLAUDE_CODE_TOOLS, normaliseTool } from "../src/harness/tools.js";
import { repoContext } from "../src/sync.js";
import {
  MAX_UPLOAD_BYTES,
  chunks,
  createdPullRequest,
  noticeToolCall,
  pushes,
  readTrailState,
  uploadQueued,
} from "../src/trail/capture.js";
import { redactJsonl, redactText, Counter, secretFile } from "../src/trail/redact.js";
import type { FakeRequest } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { gitRepo, makeProfile } from "./profiles.js";

const PR_URL = "https://github.com/Devleaps/shop/pull/12";
const GITHUB_TOKEN = "gh" + "p_" + "aB3dE5gH7j".repeat(4);
const AWS_KEY = "AK" + "IA" + "Z7Y6X5W4V3U2T1S0";
const PASSWORD = "Sup3r" + "S3cretValue!";

const tool = (name: string, input: Record<string, unknown>) => normaliseTool(CLAUDE_CODE_TOOLS, name, input);
const bash = (command: string) => tool("Bash", { command });

function record(kind: string, fields: Record<string, unknown>): string {
  return JSON.stringify({ type: kind, sessionId: "sess-1", ...fields });
}
const prompt = (text: string) => record("user", { message: { role: "user", content: text } });
function toolUse(id: string, name: string, input: Record<string, unknown>): string {
  return record("assistant", { message: { content: [{ type: "tool_use", id, name, input }] } });
}
function toolResult(id: string, output: string): string {
  return record("user", {
    message: { content: [{ type: "tool_result", tool_use_id: id, content: output }] },
    toolUseResult: { stdout: output },
  });
}

describe("which tool calls make a trail", () => {
  it("finds the pull request gh pr create made, in its output", () => {
    const response = { stdout: `Creating pull request\n${PR_URL}\n`, stderr: "" };
    expect(createdPullRequest(bash("gh pr create --fill --base main"), response)).toEqual({
      number: 12,
      url: PR_URL,
    });
    expect(createdPullRequest(bash("gh pr create --fill"), { stdout: "", stderr: "GraphQL: error" })).toBe(
      undefined,
    );
    expect(createdPullRequest(bash("gh pr view 12"), { stdout: PR_URL })).toBe(undefined);
  });

  it("finds the pull request of a GitHub MCP create_pull_request", () => {
    const call = tool("mcp__github__create_pull_request", { owner: "Devleaps", repo: "shop" });
    const response = [{ type: "text", text: JSON.stringify({ number: 12, html_url: PR_URL }) }];
    expect(createdPullRequest(call, response)).toEqual({ number: 12, url: PR_URL });
  });

  it("knows a push", () => {
    expect(pushes(bash("git push -u origin 45-invoice"))).toBe(true);
    expect(pushes(bash("git -C ../shop push"))).toBe(true);
    expect(pushes(bash("git pull"))).toBe(false);
    expect(pushes(tool("Read", { file_path: "git push" }))).toBe(false);
  });
});

describe("redaction before upload", () => {
  it("removes secrets from prompts and tool results, and keeps the rest in full", () => {
    const big = "PASSED\n".repeat(400_000);
    const lines = [
      prompt(`use ${GITHUB_TOKEN} and DB_PASSWORD=${PASSWORD}`),
      toolUse("t1", "Bash", { command: "env | grep AWS" }),
      toolResult("t1", `AWS_ACCESS_KEY_ID=${AWS_KEY}`),
      toolUse("t2", "Read", { file_path: "/repo/.env" }),
      toolResult("t2", "FEATURE=" + "blue-green"),
      toolUse("t3", "Bash", { command: "pytest" }),
      toolResult("t3", big),
    ];
    const out = redactJsonl(lines);
    for (const secret of [GITHUB_TOKEN, PASSWORD, AWS_KEY, "blue-green"])
      expect(out.text).not.toContain(secret);
    expect(out.text).toContain("[REDACTED:github_token]");
    expect(out.text).toContain("[REDACTED:secrets_file]");
    const records = out.text
      .trimEnd()
      .split("\n")
      .map((l) => JSON.parse(l) as Record<string, unknown>);
    expect((records[6]?.toolUseResult as { stdout: string }).stdout).toBe(big);
    expect(out.entries).toBe(7);
    expect(out.redactions).toBeGreaterThanOrEqual(5);
  });

  it("withholds a secrets file's contents in Codex's and Copilot's records too, also when read in an earlier part", () => {
    const value = "blue-" + "green";
    const codex = [
      {
        type: "response_item",
        payload: {
          type: "function_call",
          name: "shell",
          call_id: "c1",
          arguments: JSON.stringify({ command: ["cat", ".env"] }),
        },
      },
      {
        type: "response_item",
        payload: { type: "function_call_output", call_id: "c1", output: `FEATURE=${value}` },
      },
    ].map((record) => JSON.stringify(record));
    const copilot = [
      {
        type: "tool.execution_start",
        data: { toolCallId: "p1", toolName: "bash", arguments: { command: "cat .env" } },
      },
      {
        type: "tool.execution_complete",
        data: { toolCallId: "p1", success: true, result: { content: `FEATURE=${value}` } },
      },
    ].map((record) => JSON.stringify(record));
    for (const [call, result] of [codex, copilot] as [string, string][]) {
      expect(redactJsonl([call, result]).text).not.toContain(value);
      const { secretIds } = redactJsonl([call]);
      expect(redactJsonl([result], new Set(secretIds)).text).not.toContain(value);
    }
  });

  it("withholds a patch of a secrets file, in every form a harness records it", () => {
    const value = "blue-" + "green";
    const patch = `*** Begin Patch\n*** Update File: .env\n+FEATURE=${value}\n*** End Patch\n`;
    const shell = `cd app && apply_patch <<EOF\n${patch}EOF`;
    const data = { toolCallId: "p1", toolName: "apply_patch" };
    const call = { type: "function_call", name: "apply_patch", call_id: "c1" };
    const records = {
      "Copilot, as text": { type: "tool.execution_start", data: { ...data, arguments: patch } },
      "Copilot, as a field": {
        type: "tool.execution_start",
        data: { ...data, arguments: { command: patch } },
      },
      "Codex, custom tool": { payload: { ...call, input: patch } },
      "Codex, arguments": { payload: { ...call, arguments: JSON.stringify({ input: patch }) } },
      "Codex, command": { payload: { ...call, arguments: JSON.stringify({ command: patch }) } },
      "Codex, argument list": {
        payload: { ...call, name: "shell", arguments: JSON.stringify({ command: ["apply_patch", patch] }) },
      },
      "Codex, heredoc": {
        payload: { ...call, name: "exec_command", arguments: JSON.stringify({ cmd: shell }) },
      },
      "Codex, command event": {
        payload: { type: "exec_command_begin", call_id: "c1", command: ["bash", "-lc", shell] },
      },
      "Claude Code": JSON.parse(toolUse("t1", "Bash", { command: shell })) as unknown,
    };
    for (const [form, record] of Object.entries(records)) {
      const { text, secretIds } = redactJsonl([JSON.stringify(record)]);
      expect(text, form).not.toContain(value);
      expect(text, form).toContain("[REDACTED:secrets_file]");
      expect(secretIds, form).toHaveLength(1);
      const other = JSON.stringify(record).replaceAll(".env", "a.txt");
      expect(redactJsonl([other]).text, form).toContain(value);
    }
  });

  it("keeps stand-ins, and redacting twice changes nothing", () => {
    for (const line of ["PASSWORD=${DB_PASSWORD}", "api_key: <your-key>", "max_tokens = 4096"]) {
      const counter = new Counter();
      expect(redactText(line, counter)).toBe(line);
      expect(counter.total).toBe(0);
    }
    const once = redactText(`postgres://app:${PASSWORD}@db.example.com`, new Counter());
    expect(once).toBe("postgres://app:[REDACTED:url_credentials]@db.example.com");
    const counter = new Counter();
    expect(redactText(once, counter)).toBe(once);
    expect(counter.total).toBe(0);
  });

  it("knows secrets files", () => {
    expect(secretFile("/repo/.env.production")).toBe(true);
    expect(secretFile("C:\\repo\\.env")).toBe(true);
    expect(secretFile("/home/me/.ssh/id_ed25519")).toBe(true);
    expect(secretFile("/repo/.env.example")).toBe(false);
    expect(secretFile("/repo/src/env.ts")).toBe(false);
  });
});

describe("chunks", () => {
  it("takes complete lines only, from an offset, at most the cap per upload", () => {
    const data = Buffer.from("aaaa\nbbbb\ncccc\npartial");
    expect(chunks(data, 0, 10)).toEqual([
      { lines: ["aaaa", "bbbb"], bytes: 10 },
      { lines: ["cccc"], bytes: 5 },
    ]);
    expect(chunks(data, 10, 10)).toEqual([{ lines: ["cccc"], bytes: 5 }]);
    expect(chunks(data, 15, 10)).toEqual([]);
  });

  it("puts a marker for one line over the cap", () => {
    const [chunk] = chunks(Buffer.from(`${"x".repeat(20)}\n`), 0, 10);
    expect(chunk).toEqual({ lines: [JSON.stringify({ type: "tempa.omitted", bytes: 21 })], bytes: 21 });
  });

  it("caps an upload at 4 MiB, below tempa-api's 8 MiB", () => {
    expect(MAX_UPLOAD_BYTES).toBe(4 * 1024 * 1024);
  });
});

function profileWith(on: boolean): Profile {
  const base = makeProfile(Date.now());
  const why = { node: "devleaps.team-platform", mode: "open" as const, version: "v1" };
  return { ...base, settings: { ...base.settings, decision_trail: { value: on, why } } };
}

function setup() {
  const ctx = testContext();
  const cp = new FakeControlPlane(ctx.clock);
  const uploads: FakeRequest[] = [];
  let failing = 0;
  let poisoned = "";
  cp.extra["POST /v1/decision-trails"] = (req) => {
    if (poisoned && bodyOf(req).session_id === poisoned) return { status: 500, json: {} };
    if (failing) return { status: failing, json: { detail: "down" } };
    uploads.push(req);
    return { status: 201, json: { created: true } };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const dir = gitRepo(tempDir("tempa-shop-"), { origin: "https://github.com/Devleaps/shop.git" });
  execFileSync("git", ["-C", dir, "commit", "-q", "--allow-empty", "-m", "start"]);
  execFileSync("git", ["-C", dir, "checkout", "-q", "-b", "45-invoice-total"]);
  const repo = repoContext(dir);
  const transcript = join(tempDir(), "session.jsonl");
  writeFileSync(
    transcript,
    [prompt("Fix devleaps/shop#45"), toolUse("t1", "Bash", { command: "gh pr create --fill" })]
      .map((l) => `${l}\n`)
      .join(""),
  );
  const login = { endpoint: cp.endpoint, tenant: "devleaps" };
  const spawned: string[][] = [];
  const notice = (call: ReturnType<typeof tool>, response: unknown, on = true, session = "sess-1") =>
    noticeToolCall(
      ctx,
      {
        payload: {
          hook_event_name: "PostToolUse",
          session_id: session,
          cwd: dir,
          transcript_path: transcript,
          tool_response: response,
        },
        tool: call,
        harness: "claude-code",
        repo,
        profile: profileWith(on),
        login,
      },
      (_cmd, args) => spawned.push(args),
    );
  return {
    ctx,
    uploads,
    transcript,
    spawned,
    notice,
    fail: (value: boolean, status = 503) => {
      failing = value ? status : 0;
    },
    poison: (session: string) => {
      poisoned = session;
    },
    queue: () => {
      try {
        return readdirSync(join(ctx.tempaHome, "trails", "queue"));
      } catch {
        return [];
      }
    },
  };
}

const bodyOf = (req: FakeRequest) => JSON.parse(req.body) as Record<string, unknown>;

describe("capture", () => {
  it("with the node setting off, nothing is queued or sent", async () => {
    const t = setup();
    expect(t.notice(bash("gh pr create --fill"), { stdout: PR_URL }, false)).toBe(undefined);
    expect(t.queue()).toEqual([]);
    expect(t.spawned).toEqual([]);
    expect(await uploadQueued(t.ctx, 0)).toBe(0);
    expect(t.uploads).toEqual([]);
  });

  it("a pull request uploads the whole transcript, a later push only what is new", async () => {
    const t = setup();
    expect(t.notice(bash("gh pr create --fill"), { stdout: PR_URL })).toBe("pull_request");
    // Only queued on the hook's path: the upload is a detached `tempa trail upload`.
    expect(t.uploads).toEqual([]);
    expect(t.queue()).toHaveLength(1);
    appendFileSync(t.transcript, `${toolResult("t1", `${PR_URL}\ntoken ${GITHUB_TOKEN}`)}\n`);
    expect(await uploadQueued(t.ctx, 0)).toBe(1);
    const first = bodyOf(t.uploads[0] as FakeRequest);
    expect(first).toMatchObject({
      repo: "https://github.com/Devleaps/shop.git",
      pr_number: 12,
      pr_url: PR_URL,
      branch: "45-invoice-total",
      session_id: "sess-1",
      harness: "claude-code",
      trigger: "pull_request",
    });
    expect((first.transcript as string).trimEnd().split("\n")).toHaveLength(3);
    expect(first.transcript).not.toContain(GITHUB_TOKEN);
    expect(first.redactions).toBe(2); // the result and its toolUseResult copy

    // A push without a pull request of this session queues nothing; with one it appends the new lines.
    appendFileSync(t.transcript, `${prompt("Also handle credit notes")}\n`);
    expect(t.notice(bash("git push"), { stdout: "" })).toBe("push");
    await uploadQueued(t.ctx, 0);
    const second = bodyOf(t.uploads[1] as FakeRequest);
    expect(second.trigger).toBe("push");
    expect((second.transcript as string).trimEnd().split("\n")).toHaveLength(1);
    expect(second.transcript).toContain("credit notes");
    expect(t.queue()).toEqual([]);
  });

  it("a push to a branch without a pull request of this session queues nothing", () => {
    const t = setup();
    expect(t.notice(bash("git push"), { stdout: "" })).toBe(undefined);
    expect(t.queue()).toEqual([]);
  });

  it("a failed upload stays queued, is tried again later, and sends what came since", async () => {
    const t = setup();
    t.notice(bash("gh pr create --fill"), { stdout: PR_URL });
    t.fail(true);
    await uploadQueued(t.ctx, 0);
    expect(t.uploads).toEqual([]);
    expect(t.queue()).toHaveLength(1);
    expect(readTrailState(t.ctx, "sess-1").prs[0]?.sent).toBe(0);
    t.fail(false);
    await uploadQueued(t.ctx, 0);
    expect(t.uploads).toEqual([]); // not again at once
    appendFileSync(t.transcript, `${prompt("later")}\n`);
    t.ctx.clock.now += 61_000;
    await uploadQueued(t.ctx, 0);
    expect((bodyOf(t.uploads[0] as FakeRequest).transcript as string).trimEnd().split("\n")).toHaveLength(3);
    expect(t.queue()).toEqual([]);
  });

  it("a session whose upload keeps failing does not hold up another session's", async () => {
    const t = setup();
    t.poison("sess-1");
    t.notice(bash("gh pr create --fill"), { stdout: PR_URL });
    t.ctx.clock.now += 1000;
    t.notice(bash("gh pr create --fill"), { stdout: PR_URL }, true, "sess-2");
    expect(await uploadQueued(t.ctx, 0)).toBe(1);
    expect(t.uploads.map((req) => bodyOf(req).session_id)).toEqual(["sess-2"]);
    expect(t.queue()).toHaveLength(1);
    t.poison("");
    expect(await uploadQueued(t.ctx, 0)).toBe(0); // its own pause holds
    t.ctx.clock.now += 61_000;
    expect(await uploadQueued(t.ctx, 0)).toBe(1);
    expect(t.queue()).toEqual([]);
  });

  it("an upload the server refuses, or that failed for 30 days, is given up", async () => {
    const t = setup();
    t.notice(bash("gh pr create --fill"), { stdout: PR_URL });
    t.fail(true, 413);
    await uploadQueued(t.ctx, 0);
    expect(t.queue()).toEqual([]);
    t.notice(bash("gh pr create --fill"), { stdout: PR_URL });
    t.fail(true);
    t.ctx.clock.now += 29 * 86_400_000;
    await uploadQueued(t.ctx, 0);
    expect(t.queue()).toHaveLength(1);
    t.ctx.clock.now += 2 * 86_400_000;
    await uploadQueued(t.ctx, 0);
    expect(t.queue()).toEqual([]);
  });

  it("a push that waited 29 days still finds which pull request it is for", async () => {
    const t = setup();
    t.notice(bash("gh pr create --fill"), { stdout: PR_URL });
    await uploadQueued(t.ctx, 0);
    t.ctx.clock.now += 20 * 86_400_000;
    appendFileSync(t.transcript, `${prompt("later")}\n`);
    expect(t.notice(bash("git push"), { stdout: "" })).toBe("push");
    t.ctx.clock.now += 29 * 86_400_000; // the laptop was off
    await uploadQueued(t.ctx, 0);
    expect(t.uploads).toHaveLength(2);
  });

  it("a transcript that is not JSONL (the Gemini CLI's JSON document) is not captured", () => {
    const t = setup();
    const json = join(tempDir(), "chat.json");
    mkdirSync(tempDir(), { recursive: true });
    writeFileSync(json, "{}");
    const seen = noticeToolCall(t.ctx, {
      payload: {
        hook_event_name: "PostToolUse",
        session_id: "sess-2",
        cwd: t.ctx.cwd,
        transcript_path: json,
        tool_response: { stdout: PR_URL },
      },
      tool: bash("gh pr create"),
      harness: "gemini-cli",
      repo: repoContext(t.ctx.cwd),
      profile: profileWith(true),
      login: { endpoint: "https://tempa.example.test", tenant: "devleaps" },
    });
    expect(seen).toBe(undefined);
    expect(readFileSync(json, "utf8")).toBe("{}");
  });
});
