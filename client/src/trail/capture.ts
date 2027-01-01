// The decision trail (#678, docs/telemetry.md "Decision trail"): the agent's complete history for every pull
// request it creates, uploaded to tempa-api as evidence.
//
// The hook only notices (PostToolUse of `gh pr create` or `az repos pr create`, an MCP `create_pull_request`, or a
// later `git push` to a pull request's branch) and queues a job: no network and no transcript reading on the tool call's path. A
// detached `tempa trail upload` reads the transcript (the harness's `transcript_path`, JSONL), redacts it, and
// uploads the lines since the last segment, at most MAX_UPLOAD_BYTES per request. Everything fails open: a failed
// upload is dropped, and the next push sends what it missed.
import { execFileSync, spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { readFileSync, readdirSync, rmSync, statSync } from "node:fs";
import { join } from "node:path";

import { AuthError } from "../auth.js";
import type { Context } from "../context.js";
import { ensurePrivateDir, readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import type { Profile } from "../generated/index.js";
import { currentBranch } from "../git.js";
import type { HookPayload } from "../harness/claude-code.js";
import type { NormalisedTool } from "../harness/tools.js";
import { readSession } from "../hook/state.js";
import { HttpError, NetworkError } from "../http.js";
import type { RepoContext } from "../sync.js";
import type { RepoLogin } from "../tenants.js";
import { redactJsonl, secretToolUses } from "./redact.js";
import { Retries } from "./retry.js";
import { post } from "./send.js";
import { MAX_PART_AGE_MS, loginId, uploadOf } from "./store.js";

/** The most transcript one upload carries; tempa-api takes up to TEMPA_DECISION_TRAIL_MAX_UPLOAD_BYTES (8 MiB). */
export const MAX_UPLOAD_BYTES = 4 * 1024 * 1024;
/** How long `tempa trail upload` waits before reading, so the harness has written the tool's result. */
export const SETTLE_MS = 3000;
const PR_URL =
  /https:\/\/(?:github\.com\/[\w.-]+\/[\w.-]+\/pull|(?:dev\.azure\.com\/[\w.%-]+|[\w-]+\.visualstudio\.com)\/(?:[\w.%-]+\/){1,2}_git\/[\w.%-]+\/pullrequest)\/(\d+)/gi;
/** Azure DevOps answers a new pull request as JSON (also as JSON in a string), and names its page nowhere in it. */
const AZURE_PR_ID = /\\*"pullRequestId\\*"\s*:\s*(\d+)/;
const AZURE_REPO = /^dev\.azure\.com\//;
/** The option that names the branch a pull request goes to: `gh pr create`, `az repos pr create`. */
const BASE_OPTION = /\s(?:--base|-B|--target-branch|-t)(?:\s+|=)["']?([^\s"';&|]+)/;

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

/**
 * The pull request a tool call created, from its output; undefined when it created none. `repo` is the normalised
 * remote, which gives an Azure DevOps pull request its address. Pure.
 */
export function createdPullRequest(
  tool: NormalisedTool,
  response: unknown,
  repo: string | null = null,
): PullRequestRef | undefined {
  const creates =
    (tool.kind === "shell" && /\bgh\s+pr\s+create\b|\baz\s+repos\s+pr\s+create\b/.test(commandOf(tool))) ||
    /(?:^|_)create_pull_request$/i.test(tool.name);
  if (!creates || response === undefined || response === null) return undefined;
  const text = typeof response === "string" ? response : JSON.stringify(response);
  const found = [...text.matchAll(PR_URL)].at(-1);
  if (found) return { number: Number(found[1]), url: found[0] };
  const id = repo && AZURE_REPO.test(repo) ? AZURE_PR_ID.exec(text)?.[1] : undefined;
  return id ? { number: Number(id), url: `https://${repo}/pullrequest/${id}` } : undefined;
}

/** The branch the new pull request goes to, where the call names it. Pure. */
export function baseBranch(tool: NormalisedTool): string | undefined {
  const input = (tool.input ?? {}) as Record<string, unknown>;
  const named =
    tool.kind === "shell"
      ? BASE_OPTION.exec(commandOf(tool))?.[1]
      : [input.base, input.targetRefName].find((value) => typeof value === "string");
  return typeof named === "string" ? named.replace(/^refs\/heads\//, "") : undefined;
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
  /** What its commits are looked up with (pulls.ts); absent for one an older CLI noticed. */
  about?: { root: string; repo: string; login: RepoLogin; harness: string; base?: string };
  /** The last commit reported, where its branch started, and the base branch's commit it was looked for up to. */
  head?: string;
  start?: string;
  checked?: string;
  /** What it was merged as is known: nothing is left to look for. */
  merged?: boolean;
}

interface TrailState {
  /** The session; absent in a state an older CLI wrote. */
  session_id?: string;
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
  base?: string;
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

export function writeTrailState(ctx: Context, sessionId: string, state: TrailState): void {
  writeJsonAtomic(statePath(ctx, sessionId), { ...state, session_id: sessionId }, { dirMode: 0o700 });
}

/** The sessions on this machine that created a pull request. */
export function trailStates(ctx: Context): { session: string; state: TrailState }[] {
  let names: string[];
  try {
    names = readdirSync(trailDir(ctx));
  } catch {
    return [];
  }
  return names.flatMap((name) => {
    if (!/^[0-9a-f]{32}\.json$/.test(name)) return [];
    const state = readJsonLenient<TrailState>(join(trailDir(ctx), name));
    return state?.session_id && state.prs.length ? [{ session: state.session_id, state }] : [];
  });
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

export const detached: Spawner = (command, args, env) => {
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
    const pr = createdPullRequest(tool, payload.tool_response, repo.repo);
    if (!pr && !pushes(tool)) return undefined;
    const root = repo.git?.root ?? repo.dir;
    const branch = currentBranch(root) ?? null;
    if (!pr && !hasPullRequestOn(ctx, payload.session_id, repo.repo, branch)) return undefined;
    const work = readSession(ctx, payload.session_id).work?.key;
    const base = pr && baseBranch(tool);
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
      ...(base ? { base } : {}),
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

/**
 * A session's state is needed while it can still push: forget the ones untouched for STATE_MAX_AGE_MS. A push up to
 * 30 days after the last one still finds it when its upload waits as long as it may.
 */
const STATE_MAX_AGE_MS = MAX_PART_AGE_MS + 30 * 86_400_000;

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

export function queuedJobs(ctx: Context): string[] {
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

export function headSha(root: string): string | undefined {
  try {
    const sha = execFileSync("git", ["-C", root, "rev-parse", "HEAD"], {
      encoding: "utf8",
      timeout: 2000,
      stdio: ["ignore", "pipe", "ignore"],
    });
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
  await post(ctx, { path: "/decision-trails", login: job.login, body });
}

const aboutOf = (job: TrailJob): NonNullable<TrailPullRequest["about"]> => ({
  root: job.root,
  repo: job.repo,
  login: job.login,
  harness: job.harness,
  ...(job.base ? { base: job.base } : {}),
});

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
      about: aboutOf(job),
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
  for (const pr of prs) pr.about ??= aboutOf(job);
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

/** Whether an upload that failed may work later. What the server refuses, or a transcript that is gone, will not. */
function mayWorkLater(err: unknown): boolean {
  if (err instanceof HttpError) return err.status === 401 || err.status === 429 || err.status >= 500;
  return err instanceof NetworkError || err instanceof AuthError;
}

/** A job's place among the pauses: apart from the session trails, which an older server may not have. */
const jobUpload = (job: TrailJob) => uploadOf(`${loginId(job.login)}-pull-requests`, job.session_id);

/** The jobs not tried yet: what failed least first, then the oldest. One that cannot be read is removed. */
function jobsLeft(ctx: Context, retries: Retries, tried: Set<string>): { file: string; job: TrailJob }[] {
  const jobs = queuedJobs(ctx)
    .filter((file) => !tried.has(file))
    .flatMap((file) => {
      const job = readJsonLenient<TrailJob>(file);
      if (!job) rmSync(file, { force: true });
      return job ? [{ file, job }] : [];
    });
  return retries.inOrder(jobs, ({ job }) => jobUpload(job));
}

/**
 * Upload the pull requests' jobs, a session's in order. One that failed and may work later stays in the queue for
 * the next worker, up to MAX_PART_AGE_MS (the session's own trail has the same lines); the next push also sends
 * what it missed. The caller holds the worker's lock. Returns how many were done.
 */
export async function uploadQueued(ctx: Context, settleMs = SETTLE_MS): Promise<number> {
  let done = 0;
  pruneStates(ctx);
  if (settleMs > 0) await ctx.sleep(settleMs);
  const retries = new Retries(ctx);
  const tried = new Set<string>();
  const next = () => jobsLeft(ctx, retries, tried)[0];
  for (let one = next(); one; one = next()) {
    const { file, job } = one;
    const upload = jobUpload(job);
    tried.add(file);
    if (retries.waits(upload)) continue;
    try {
      await uploadJob(ctx, job);
      retries.worked(upload);
      done += 1;
    } catch (err) {
      if (mayWorkLater(err) && ctx.now() - Date.parse(job.queued_at) < MAX_PART_AGE_MS) {
        retries.failed(upload, err);
        continue;
      }
      retries.gaveUp(upload);
    }
    rmSync(file, { force: true });
  }
  return done;
}
