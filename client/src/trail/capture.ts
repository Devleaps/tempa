// The decision trail (#678, docs/telemetry.md "Decision trail"): the agent's complete history for every pull
// request it creates, uploaded to tempa-api as evidence.
//
// The hook only notices (PostToolUse of `gh pr create`, a GitHub MCP `create_pull_request`, or a later `git push`
// to a pull request's branch) and queues a job: no network and no transcript reading on the tool call's path. A
// detached `tempa trail upload` reads the transcript (the harness's `transcript_path`, JSONL), redacts it, and
// uploads the lines since the last segment, at most MAX_UPLOAD_BYTES per request. Everything fails open: a failed
// upload is dropped, and the next push sends what it missed.
import { execFileSync, spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { closeSync, openSync, readFileSync, readdirSync, rmSync, statSync } from "node:fs";
import { join } from "node:path";

import { authedRequest } from "../auth.js";
import type { Context } from "../context.js";
import { ensurePrivateDir, readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import type { Profile } from "../generated/index.js";
import { currentBranch } from "../git.js";
import type { HookPayload } from "../harness/claude-code.js";
import type { NormalisedTool } from "../harness/tools.js";
import { readSession } from "../hook/state.js";
import type { RepoContext } from "../sync.js";
import type { RepoLogin } from "../tenants.js";
import { rootOnlyHeaders } from "../tenants.js";
import { redactJsonl, secretToolUses } from "./redact.js";

/** The most transcript one upload carries; tempa-api takes up to TEMPA_DECISION_TRAIL_MAX_UPLOAD_BYTES (8 MiB). */
export const MAX_UPLOAD_BYTES = 4 * 1024 * 1024;
/** How long `tempa trail upload` waits before reading, so the harness has written the tool's result. */
export const SETTLE_MS = 3000;
const UPLOAD_TIMEOUT_MS = 30_000;
const LOCK_STALE_MS = 10 * 60_000;
const PR_URL = /https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/pull\/(\d+)/g;

export interface PullRequestRef {
  number: number;
  url: string;
}

/** Whether the repo's profile turns the decision trail on (off without the plan: `needs_plan`). */
export function trailEnabled(profile: Profile | undefined): boolean {
  return profile?.settings?.decision_trail?.value === true;
}

function commandOf(tool: NormalisedTool): string {
  const input = (tool.input ?? {}) as Record<string, unknown>;
  const command = input.command ?? input.cmd;
  if (Array.isArray(command)) return command.join(" ");
  return typeof command === "string" ? command : "";
}

/** The pull request a tool call created, from its output; undefined when it created none. Pure. */
export function createdPullRequest(tool: NormalisedTool, response: unknown): PullRequestRef | undefined {
  const creates =
    (tool.kind === "shell" && /\bgh\s+pr\s+create\b/.test(commandOf(tool))) ||
    /(?:^|_)create_pull_request$/i.test(tool.name);
  if (!creates || response === undefined || response === null) return undefined;
  const text = typeof response === "string" ? response : JSON.stringify(response);
  const found = [...text.matchAll(PR_URL)].at(-1);
  return found ? { number: Number(found[1]), url: found[0] } : undefined;
}

/** Whether a tool call pushes (`git push`). Pure. */
export function pushes(tool: NormalisedTool): boolean {
  return tool.kind === "shell" && /\bgit\s+(?:-C\s+\S+\s+)?push\b/.test(commandOf(tool));
}

// --- state and queue ----------------------------------------------------------------------------------------

/** A pull request this session created, and how much of the transcript it has (bytes of complete lines). */
export interface TrailPullRequest {
  repo: string | null;
  number: number;
  url: string;
  branch: string | null;
  sent: number;
}

interface TrailState {
  prs: TrailPullRequest[];
}

export interface TrailJob {
  trigger: "pull_request" | "push";
  session_id: string;
  transcript_path: string;
  /** The repo's remote, as the profile was asked for it. */
  repo: string;
  /** The normalised remote (`github.com/org/repo`), to match the session's pull requests. */
  repo_key: string | null;
  root: string;
  harness: string;
  branch: string | null;
  profile_version: string;
  work_item?: string;
  pr?: PullRequestRef;
  login: RepoLogin;
  queued_at: string;
}

function trailDir(ctx: Context): string {
  return join(ctx.tempaHome, "trails");
}

function queueDir(ctx: Context): string {
  return join(trailDir(ctx), "queue");
}

function statePath(ctx: Context, sessionId: string): string {
  const id = createHash("sha256").update(sessionId).digest("hex").slice(0, 32);
  return join(trailDir(ctx), `${id}.json`);
}

export function readTrailState(ctx: Context, sessionId: string): TrailState {
  return readJsonLenient<TrailState>(statePath(ctx, sessionId)) ?? { prs: [] };
}

function writeTrailState(ctx: Context, sessionId: string, state: TrailState): void {
  writeJsonAtomic(statePath(ctx, sessionId), state, { dirMode: 0o700 });
}

/** Whether this session created a pull request on `branch` of `repoKey` (so a push to it appends). */
export function hasPullRequestOn(
  ctx: Context,
  sessionId: string,
  repoKey: string | null,
  branch: string | null,
): boolean {
  return readTrailState(ctx, sessionId).prs.some((pr) => pr.repo === repoKey && pr.branch === branch);
}

/** Queue an upload for `tempa trail upload`. Never throws. */
export function queueJob(ctx: Context, job: TrailJob): boolean {
  try {
    ensurePrivateDir(trailDir(ctx));
    const name = `${String(ctx.now()).padStart(15, "0")}-${randomUUID()}.json`;
    writeJsonAtomic(join(queueDir(ctx), name), job, { dirMode: 0o700 });
    return true;
  } catch {
    return false;
  }
}

export type Spawner = (command: string, args: string[], env: Record<string, string | undefined>) => void;

const detached: Spawner = (command, args, env) => {
  // Never the hook's stdio: the harness waits for the hook's pipes to close.
  spawn(command, args, { detached: true, stdio: "ignore", env }).unref();
};

/** Start `tempa trail upload` in the background; the hook returns at once. Only from the real CLI. */
export function startUploader(ctx: Context, spawner: Spawner = detached): boolean {
  const script = process.argv[1];
  const standalone = ctx.runtime?.standalone === true;
  if (!ctx.runtime || (!script && !standalone)) return false;
  try {
    const args = standalone ? ["trail", "upload"] : [script as string, "trail", "upload"];
    spawner(process.execPath, args, { ...ctx.env, TEMPA_HOME: ctx.tempaHome });
    return true;
  } catch {
    return false;
  }
}

export interface Noticed {
  payload: HookPayload;
  tool: NormalisedTool;
  harness: string;
  repo: RepoContext;
  profile: Profile | undefined;
  login: RepoLogin | undefined;
}

/**
 * PostToolUse: queue an upload when the call created a pull request, or pushed to the branch of one this session
 * created, and the repo's profile turns the decision trail on. Cheap and silent: no network, no transcript read,
 * and a git call only for a pull request or a push. Never throws. Returns what it queued.
 */
export function noticeToolCall(
  ctx: Context,
  seen: Noticed,
  spawner: Spawner = detached,
): TrailJob["trigger"] | undefined {
  try {
    const { payload, tool, repo, profile, login } = seen;
    const transcript = payload.transcript_path;
    if (!trailEnabled(profile) || !profile || !login || !repo.remote || !transcript) return undefined;
    // Appending per push needs a transcript in lines (Claude Code, Codex): not a JSON document (Gemini CLI).
    if (!/\.jsonl$/i.test(transcript)) return undefined;
    const pr = createdPullRequest(tool, payload.tool_response);
    if (!pr && !pushes(tool)) return undefined;
    const root = repo.git?.root ?? repo.dir;
    const branch = currentBranch(root) ?? null;
    if (!pr && !hasPullRequestOn(ctx, payload.session_id, repo.repo, branch)) return undefined;
    const work = readSession(ctx, payload.session_id).work?.key;
    const job: TrailJob = {
      trigger: pr ? "pull_request" : "push",
      session_id: payload.session_id,
      transcript_path: transcript,
      repo: repo.remote,
      repo_key: repo.repo,
      root,
      harness: seen.harness,
      branch,
      profile_version: profile.version,
      ...(work ? { work_item: work } : {}),
      ...(pr ? { pr } : {}),
      login,
      queued_at: new Date(ctx.now()).toISOString(),
    };
    if (!queueJob(ctx, job)) return undefined;
    startUploader(ctx, spawner);
    return job.trigger;
  } catch {
    return undefined;
  }
}

// --- the upload ---------------------------------------------------------------------------------------------

/** One process works the queue at a time; a lock older than LOCK_STALE_MS is taken over. */
function lock(ctx: Context): (() => void) | undefined {
  ensurePrivateDir(trailDir(ctx));
  const path = join(trailDir(ctx), "upload.lock");
  try {
    if (Date.now() - statSync(path).mtimeMs > LOCK_STALE_MS) rmSync(path, { force: true });
  } catch {
    // no lock
  }
  try {
    closeSync(openSync(path, "wx", 0o600));
  } catch {
    return undefined;
  }
  return () => rmSync(path, { force: true });
}

/** A session's state is needed while it can still push: forget the ones untouched for STATE_MAX_AGE_MS. */
const STATE_MAX_AGE_MS = 30 * 86_400_000;

function pruneStates(ctx: Context): void {
  try {
    for (const name of readdirSync(trailDir(ctx))) {
      const path = join(trailDir(ctx), name);
      if (name.endsWith(".json") && ctx.now() - statSync(path).mtimeMs > STATE_MAX_AGE_MS) {
        rmSync(path, { force: true });
      }
    }
  } catch {
    // best effort
  }
}

function queued(ctx: Context): string[] {
  try {
    return readdirSync(queueDir(ctx))
      .filter((name) => name.endsWith(".json"))
      .sort()
      .map((name) => join(queueDir(ctx), name));
  } catch {
    return [];
  }
}

/** The complete lines of the transcript from byte `from`, split into uploads of at most `max` bytes each. */
export function chunks(
  data: Buffer,
  from: number,
  max = MAX_UPLOAD_BYTES,
): { lines: string[]; bytes: number }[] {
  const end = data.lastIndexOf(0x0a);
  if (end < from) return [];
  const out: { lines: string[]; bytes: number }[] = [];
  let current: { lines: string[]; bytes: number } = { lines: [], bytes: 0 };
  let at = from;
  while (at <= end) {
    const next = data.indexOf(0x0a, at);
    const size = next - at + 1;
    const raw = data.subarray(at, next).toString("utf8");
    // A single line over the cap goes as a marker that names its size: the cap is per upload.
    const line = size > max ? JSON.stringify({ type: "tempa.omitted", bytes: size }) : raw;
    if (current.bytes && current.bytes + size > max) {
      out.push(current);
      current = { lines: [], bytes: 0 };
    }
    current.lines.push(line);
    current.bytes += size;
    at = next + 1;
  }
  if (current.bytes) out.push(current);
  return out;
}

function headSha(root: string): string | undefined {
  try {
    const sha = execFileSync("git", ["-C", root, "rev-parse", "HEAD"], { encoding: "utf8", timeout: 2000 });
    return /^[0-9a-f]{7,64}$/.test(sha.trim()) ? sha.trim() : undefined;
  } catch {
    return undefined;
  }
}

async function send(ctx: Context, job: TrailJob, pr: TrailPullRequest, lines: string[], ids: Set<string>) {
  const redacted = redactJsonl(lines, ids);
  if (!redacted.entries) return;
  const sha = headSha(job.root);
  const body = {
    repo: job.repo,
    pr_number: pr.number,
    pr_url: pr.url,
    branch: pr.branch,
    ...(sha ? { head_sha: sha } : {}),
    ...(job.work_item ? { work_item: job.work_item } : {}),
    session_id: job.session_id,
    harness: job.harness,
    profile_version: job.profile_version,
    trigger: job.trigger,
    transcript: redacted.text,
    redactions: redacted.redactions,
  };
  await authedRequest(ctx, "/decision-trails", {
    method: "POST",
    headers: { "content-type": "application/json", ...rootOnlyHeaders(job.login) },
    body: JSON.stringify(body),
    timeoutMs: UPLOAD_TIMEOUT_MS,
    tenant: job.login.tenant,
    endpoint: job.login.endpoint,
  });
}

/** The session's pull requests this job uploads for, the pull request it created added to the state. */
function targets(state: TrailState, job: TrailJob): TrailPullRequest[] {
  if (job.trigger === "pull_request" && job.pr) {
    const known = state.prs.find((pr) => pr.repo === job.repo_key && pr.number === job.pr?.number);
    if (known) return [known];
    const created = {
      repo: job.repo_key,
      number: job.pr.number,
      url: job.pr.url,
      branch: job.branch,
      sent: 0,
    };
    state.prs.push(created);
    return [created];
  }
  return state.prs.filter((pr) => pr.repo === job.repo_key && pr.branch === job.branch);
}

/** Upload one job: per pull request, the transcript lines it does not have yet. Stops at the first failure. */
export async function uploadJob(ctx: Context, job: TrailJob): Promise<void> {
  const state = readTrailState(ctx, job.session_id);
  const prs = targets(state, job);
  writeTrailState(ctx, job.session_id, state);
  if (!prs.length) return;
  const data = readFileSync(job.transcript_path);
  // Tool calls that touched a secrets file anywhere in the session: their results go whole, in any segment.
  const ids = secretToolUses(
    data
      .toString("utf8")
      .split("\n")
      .flatMap((line) => {
        try {
          return [JSON.parse(line) as unknown];
        } catch {
          return [];
        }
      }),
  );
  for (const pr of prs) {
    for (const chunk of chunks(data, pr.sent)) {
      await send(ctx, job, pr, chunk.lines, ids);
      pr.sent += chunk.bytes;
      writeTrailState(ctx, job.session_id, state);
    }
  }
}

/** `tempa trail upload`: work the queue until it is empty. Fails open: a job that fails is dropped. */
export async function uploadQueued(ctx: Context, settleMs = SETTLE_MS): Promise<number> {
  const release = lock(ctx);
  if (!release) return 0;
  let done = 0;
  try {
    pruneStates(ctx);
    if (settleMs > 0) await ctx.sleep(settleMs);
    for (let files = queued(ctx); files.length; files = queued(ctx)) {
      for (const file of files) {
        const job = readJsonLenient<TrailJob>(file);
        rmSync(file, { force: true });
        if (!job) continue;
        try {
          await uploadJob(ctx, job);
          done += 1;
        } catch {
          // fail open: the next push sends what this one missed
        }
      }
    }
  } finally {
    release();
  }
  return done;
}
