// `tempa hook --harness <id>`: one hook event in, at most one JSON object out. The logic is the same for every
// harness; a `HookDialect` holds what differs (tool names, output formats, hints). Claude Code's dialect is here,
// another harness's adapter brings its payload into Claude Code's shape and passes its own (TEMPA-160).
import { execFile } from "node:child_process";
import { join, resolve } from "node:path";

import { detectAccount, lastAccount, readAttestation, rememberAccount } from "../account/detect.js";
import type { AccountClassification, AccountKind } from "../account/kind.js";
import { accountPolicy, checkAccount, toolReason } from "../account/policy.js";
import { AuthError, authedRequest } from "../auth.js";
import { loginKey, rememberCliUpdate, rememberedCliUpdate, updateNotice } from "../cli-version.js";
import { readUserConfig } from "../config.js";
import type { Context } from "../context.js";
import { defaultEndpoint, defaultTenant, loadCredentials, tenantOf } from "../credentials.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import { HttpError, isSuspended } from "../http.js";
import { installationId } from "../installation.js";
import type { Decision, Profile, TempaEvent } from "../generated/index.js";
import type { HarnessId, HookOutput } from "../harness/adapter.js";
import { cachedDiscovery } from "../discovery.js";
import type { HookDecision, HookPayload, PermissionDecision } from "../harness/claude-code.js";
import {
  blockPrompt,
  claudeTool,
  isKnownEvent,
  respond,
  preToolUse,
  sessionStart,
  toEvent,
} from "../harness/claude-code.js";
import type { NormalisedTool, ToolTable } from "../harness/tools.js";
import { claudeCodeRenderer } from "../render/claude-code.js";
import { renderProfile, renderSession } from "../render/index.js";
import type { Renderer } from "../render/plan.js";
import { afterSync } from "../telemetry/after-sync.js";
import { emit, flush } from "../telemetry/events.js";
import { rememberRuntime } from "../runtime.js";
import { rememberClaudeConfig } from "../claude-config.js";
import type { RepoContext } from "../sync.js";
import { loadVerifiedCache, repoContext, syncIntervalMs, syncProfile } from "../sync.js";
import type { RepoLogin } from "../tenants.js";
import { ambiguityWarning, loginForRepo, repoEndpoint, rootOnlyHeaders, rootRuleNotice } from "../tenants.js";
import { VERSION } from "../version.js";
import { trackWork } from "../work/track.js";
import { noticeToolCall } from "../trail/capture.js";
import { noticeSession } from "../trail/notice.js";
import { hasPerUser, signInNotice, unconnected } from "../mcp/sign-ins.js";
import type { Evaluator, LocalFallback } from "../policy/local.js";
import { localShellDecision } from "../policy/local.js";
import { shellCommandOf, waive } from "../policy/exceptions.js";
import { ensureModule, pruneModules } from "../policy/modules.js";
import { announceProfileChanges } from "../profile-changes.js";
import type { RememberedFailMode } from "./no-profile.js";
import { NO_PROFILE_FIX, noProfileDecision, noProfileMessage, rememberedFailMode } from "./no-profile.js";
import type { ToolKind } from "../generated/index.js";
import type { PathReach } from "./paths.js";
import { FILE_KINDS, pathReach, toolPaths } from "./paths.js";
import { commandShape } from "./command-shape.js";
import { blockReason, findSecrets } from "./secrets.js";
import { loggedReason, nextStep } from "./when-denied.js";
import { CLAUDE_CODE_TOOLS, isReadOnly } from "../harness/tools.js";
import type { OfflineCause } from "./rules.js";
import { NO_PROFILE_REASON, checkMcp, noProfileReason, offlineDecision, profileMcp } from "./rules.js";
import type { SessionState } from "./state.js";
import {
  endSession,
  pruneSessions,
  readSession,
  recordOffline,
  rememberSessionRepo,
  sessionRepos,
  writeSession,
} from "./state.js";
import type { SummaryLayout } from "./summary.js";
import { CLAUDE_CODE_LAYOUT, HARD_CAP, clip, noProfileContext, profileSummary } from "./summary.js";

export type { HookOutput };

/**
 * Claude Code's /v1/decide budget. Every hook is a new process on a cold connection (DNS, TCP, TLS and maybe a
 * token refresh), which on a managed Windows laptop or behind TLS inspection takes more than a second: with 1 s
 * every MCP call there fell back to the offline rules and asked. PreToolUse's 10 s manifest timeout leaves room.
 */
export const DEFAULT_DECIDE_TIMEOUT_MS = 3000;
/**
 * The tool kinds a PostToolUse asks /v1/decide about: the server judges only file edits after the fact
 * (api/tempa_api/tool_kinds.py FILE_EDIT_KINDS, used by policy_engine's `tool.post`); change the two together.
 */
export const POST_GUIDANCE_KINDS: ReadonlySet<ToolKind> = new Set(["write", "edit"]);
const SESSION_START_TIMEOUT_MS = 3000;
const MODULE_DOWNLOAD_TIMEOUT_MS = 2000;
/** How long SessionStart waits to learn which per-user MCP servers still need a sign-in (TEMPA-283). */
const SIGN_IN_CHECK_MS = 1500;
const HEARTBEAT_EVERY_MS = 10 * 60_000;

/** What differs per harness in answering a hook event. The payload is always in Claude Code's shape. */
export interface HookDialect {
  harness: HarnessId;
  /** The tool table for the payload's tool names; its `harness` goes into every event. */
  tools: ToolTable;
  /** The harness's version, for events and heartbeats. */
  version(ctx: Context): string;
  /** Refresh what `version` reads, in the background of session start. */
  refreshVersion?(ctx: Context): Promise<void>;
  /** The /v1/decide budget unless TEMPA_DECIDE_TIMEOUT_MS or the config sets one: well inside the hook timeout. */
  decideTimeoutMs: number;
  preToolUse(
    decision: PermissionDecision | undefined,
    reason?: string,
    additionalContext?: string | null,
  ): HookOutput;
  /** A remote decision as the harness's output, after its degrade rules. */
  respond(decision: Decision, on: "tool.pre" | "tool.post"): HookOutput;
  sessionStart(additionalContext: string, systemMessage?: string): HookOutput;
  /** Block a prompt that holds a secret; undefined where the harness cannot block prompts. */
  blockPrompt(reason: string): HookOutput;
  /** A login error message in the harness's words. */
  loginHint(message: string): string;
  /** Session start context for a session that is not logged in. */
  notLoggedIn: string;
  /**
   * Renders the profile into the repo at session start, in the harness's own layout. Unset for a harness without a
   * renderer: the session start summary then carries the standards' full text.
   */
  renderer?: Renderer;
  /** Where the summary says the rendered files are. */
  layout: SummaryLayout;
  /**
   * Whether the harness itself asks the developer before this call (Codex's execpolicy `prompt` rules, TEMPA-143).
   * An ask then gets no decision from the hook, so the harness's own prompt asks instead of Tempa denying.
   */
  asksItself?(call: NativeAskCall): boolean;
}

/** What a dialect needs to tell whether the harness asks for a call itself. */
export interface NativeAskCall {
  ctx: Context;
  payload: HookPayload;
  tool: NormalisedTool;
  profile: Profile | undefined;
  repo: RepoContext;
}

/** What the offline rules and the answer need after /v1/decide gives up, inside the hook's deadline (#592). */
export const AFTER_DECIDE_MS = 300;

/**
 * The /v1/decide budget: TEMPA_DECIDE_TIMEOUT_MS, the config or the harness's default, cut to end AFTER_DECIDE_MS
 * before the hook's deadline, so the offline rules still answer in time instead of the deadline's deny.
 */
export function decideTimeoutMs(ctx: Context, fallback = DEFAULT_DECIDE_TIMEOUT_MS): number {
  return insideDeadline(ctx, configuredDecideTimeoutMs(ctx, fallback));
}

/**
 * The budget for a shell call the server checks on PyPI (`uv add`, `pip install`): the server looks the package
 * up first, which a first lookup of a package can take most of a second for, and the developer waits for an
 * install anyway. Without the answer the local one is "could not reach PyPI", a deny.
 */
export const PYPI_DECIDE_TIMEOUT_MS = 3000;

/** The /v1/decide budget for a PyPI check: at least PYPI_DECIDE_TIMEOUT_MS, inside the hook's deadline too. */
export function pypiDecideTimeoutMs(ctx: Context, fallback = DEFAULT_DECIDE_TIMEOUT_MS): number {
  return insideDeadline(ctx, Math.max(configuredDecideTimeoutMs(ctx, fallback), PYPI_DECIDE_TIMEOUT_MS));
}

function insideDeadline(ctx: Context, wanted: number): number {
  if (ctx.deadlineAt === undefined) return wanted;
  return Math.max(1, Math.min(wanted, ctx.deadlineAt - Date.now() - AFTER_DECIDE_MS));
}

function configuredDecideTimeoutMs(ctx: Context, fallback: number): number {
  const fromEnv = Number(ctx.env.TEMPA_DECIDE_TIMEOUT_MS);
  if (Number.isFinite(fromEnv) && fromEnv > 0) return fromEnv;
  try {
    const fromConfig = readUserConfig(ctx).decide_timeout_ms;
    if (typeof fromConfig === "number" && fromConfig > 0) return fromConfig;
  } catch {
    // unreadable config: use the default
  }
  return fallback;
}

class DeadlineError extends Error {}

/** Resolve or give up after `ms`, whatever the promise is still waiting for (a refresh lock, a slow server). */
function withDeadline<T>(promise: Promise<T>, ms: number): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new DeadlineError(`no answer within ${ms} ms`)), ms);
  });
  return Promise.race([promise, deadline]).finally(() => clearTimeout(timer));
}

// --- local state shared by hooks -----------------------------------------------------------------------

interface ClientState {
  claude_version?: string;
  claude_version_checked_at?: string;
  /** `copilot --version` (TEMPA-165); Copilot does not tell its hooks its version. */
  copilot_version?: string;
  copilot_version_checked_at?: string;
  /** `codex --version` (TEMPA-142); Codex does not tell its hooks its version either. */
  codex_version?: string;
  codex_version_checked_at?: string;
  /** `gemini --version` (TEMPA-152); the Gemini CLI does not tell its hooks its version. */
  gemini_version?: string;
  gemini_version_checked_at?: string;
  /** `agy --version` (TEMPA-178); Antigravity does not tell its hooks its version. */
  agy_version?: string;
  agy_version_checked_at?: string;
  /** Before TEMPA-066: the last heartbeat of the (only) login. */
  last_heartbeat_at?: string;
  /** The last heartbeat per tenant login. */
  heartbeats?: Record<string, string>;
}

function statePath(ctx: Context): string {
  return join(ctx.tempaHome, "state.json");
}

function readState(ctx: Context): ClientState {
  return readJsonLenient<ClientState>(statePath(ctx)) ?? {};
}

function updateState(ctx: Context, patch: Partial<ClientState>): void {
  try {
    writeJsonAtomic(statePath(ctx), { ...readState(ctx), ...patch }, { dirMode: 0o700 });
  } catch {
    // best effort
  }
}

export function harnessVersion(ctx: Context): string {
  return ctx.env.CLAUDE_CODE_VERSION ?? readState(ctx).claude_version ?? "unknown";
}

/** The Copilot CLI's version as `copilot --version` last reported it (TEMPA-165); `unknown` before that. */
export function copilotVersion(ctx: Context): string {
  return readState(ctx).copilot_version ?? "unknown";
}

/** The Codex CLI's version as `codex --version` last reported it (TEMPA-142); `unknown` before that. */
export function codexVersion(ctx: Context): string {
  return readState(ctx).codex_version ?? "unknown";
}

/** The Gemini CLI's version as `gemini --version` last reported it (TEMPA-152); `unknown` before that. */
export function geminiVersion(ctx: Context): string {
  return readState(ctx).gemini_version ?? "unknown";
}

/** Antigravity's version as `agy --version` last reported it (TEMPA-178); `unknown` before that. */
export function antigravityVersion(ctx: Context): string {
  return readState(ctx).agy_version ?? "unknown";
}

/** `<binary> --version` once a day, in the background of SessionStart; TEMPA_SKIP_HARNESS_VERSION skips it. */
function refreshVersion(
  ctx: Context,
  binary: "claude" | "copilot" | "codex" | "gemini" | "agy",
): Promise<void> {
  const state = readState(ctx);
  const stamp = state[`${binary}_version_checked_at`];
  const checked = stamp ? Date.parse(stamp) : 0;
  const skip = ctx.env.TEMPA_SKIP_HARNESS_VERSION || ctx.env.TEMPA_SKIP_CLAUDE_VERSION;
  if (ctx.now() - checked < 86_400_000 || skip) return Promise.resolve();
  return new Promise((resolve) => {
    execFile(binary, ["--version"], { timeout: 1500 }, (err, stdout) => {
      const version = err ? undefined : /\d+\.\d+\.\d+/.exec(stdout)?.[0];
      updateState(ctx, {
        [`${binary}_version_checked_at`]: new Date(ctx.now()).toISOString(),
        ...(version ? { [`${binary}_version`]: version } : {}),
      });
      resolve();
    });
  });
}

export const refreshClaudeVersion = (ctx: Context) => refreshVersion(ctx, "claude");
export const refreshCopilotVersion = (ctx: Context) => refreshVersion(ctx, "copilot");
export const refreshCodexVersion = (ctx: Context) => refreshVersion(ctx, "codex");
export const refreshGeminiVersion = (ctx: Context) => refreshVersion(ctx, "gemini");
export const refreshAntigravityVersion = (ctx: Context) => refreshVersion(ctx, "agy");

// --- helpers -------------------------------------------------------------------------------------------

function cachedProfile(ctx: Context, repo: RepoContext): Profile | undefined {
  try {
    return loadVerifiedCache(ctx, repoEndpoint(ctx, repo.key), repo.key)?.profile;
  } catch {
    return undefined;
  }
}

function event(
  ctx: Context,
  d: HookDialect,
  payload: HookPayload,
  repo: RepoContext,
  profile?: Profile,
): TempaEvent {
  const e = toEvent(
    payload,
    {
      harnessVersion: d.version(ctx),
      repo: repo.repo,
      now: ctx.now(),
      capturePrompt: profile?.telemetry.log_prompts ?? false,
      captureToolResponse: profile?.telemetry.log_tool_details ?? false,
    },
    d.tools,
  );
  // The profile's endpoint names, where the harness sanitised them (Codex, TEMPA-149).
  if (e.tool?.mcp) e.tool.mcp = profileMcp(e.tool.mcp, profile) ?? e.tool.mcp;
  return e;
}

const DECISIONS = new Set(["allow", "deny", "ask", "guidance", "defer"]);

export async function decide(
  ctx: Context,
  body: TempaEvent,
  timeoutMs: number,
  login?: RepoLogin,
): Promise<Decision> {
  const request = authedRequest<Decision>(ctx, "/decide", {
    method: "POST",
    // Strict mode's root rule (TEMPA-290): decided with the tenant's root profile, as the session's profile is.
    headers: { "content-type": "application/json", ...rootOnlyHeaders(login) },
    body: JSON.stringify(body),
    timeoutMs,
    ...(login ? { tenant: login.tenant, endpoint: login.endpoint } : {}),
  });
  const { body: decision } = await withDeadline(request, timeoutMs);
  if (!decision || !DECISIONS.has(decision.decision))
    throw new Error("the control plane sent an unknown decision");
  return decision;
}

/** How long a session skips /v1/decide after a 429: the server's Retry-After, within these bounds. */
const DEFAULT_DECIDE_BACKOFF_S = 5;
const MAX_DECIDE_BACKOFF_S = 60;

/** /v1/decide is skipped while the session backs off from its rate limit (no request was made). */
class RateLimited extends Error {
  constructor() {
    super("Tempa's rate limit was reached; backing off");
  }
}

function isRateLimited(err: unknown): err is HttpError {
  return err instanceof HttpError && err.status === 429;
}

/**
 * Why /v1/decide gave no decision. A control plane older than the CLI refuses a field it does not know with a 422
 * (TEMPA-195: `tool.kind` before TEMPA-125), which is not the same as not answering.
 */
function offlineCause(err: Error): OfflineCause {
  if (err instanceof RateLimited || isRateLimited(err)) return "rate-limited";
  if (isSuspended(err)) return "suspended";
  if (err instanceof HttpError && (err.status === 400 || err.status === 422)) return "rejected";
  if (err instanceof HttpError && err.status >= 500) return "server-error";
  return "unreachable";
}

function backingOff(ctx: Context, state: SessionState): boolean {
  return !!state.decide_retry_at && Date.parse(state.decide_retry_at) > ctx.now();
}

/**
 * The tenant or device is over its decide limit (TEMPA-056): skip /v1/decide in this session until the
 * server's Retry-After has passed, so tool calls go straight to the offline rules instead of adding load.
 */
function backOff(ctx: Context, state: SessionState, err: HttpError): void {
  const seconds = Math.min(err.retryAfterSeconds ?? DEFAULT_DECIDE_BACKOFF_S, MAX_DECIDE_BACKOFF_S);
  state.decide_retry_at = new Date(ctx.now() + seconds * 1000).toISOString();
  try {
    writeSession(ctx, state);
  } catch {
    // an unwritable session file only costs the backoff
  }
}

function cacheAgeSeconds(ctx: Context, repo: RepoContext): number {
  try {
    const cached = loadVerifiedCache(ctx, repoEndpoint(ctx, repo.key), repo.key);
    return cached ? Math.max(0, Math.round((ctx.now() - Date.parse(cached.meta.fetched_at)) / 1000)) : 0;
  } catch {
    return 0;
  }
}

/**
 * Where a decision was taken (TEMPA-123b): `local` on the laptop (the policy module, the account and MCP rules),
 * `remote` by /v1/decide, `offline` by the cached profile's offline rules.
 */
export type DecisionSource = "local" | "remote" | "offline";

interface DecisionAttributes {
  decision: string;
  /**
   * A policy's reason (TEMPA-259): a deny's or an ask's goes into the event as `decision_reason`, as
   * `loggedReason` keeps it, only when the repo's profile turns on `log_tool_details` (it can quote the command).
   */
  reason?: string | null;
  /** The repo's profile turns on `log_tool_details`. */
  toolDetails?: boolean;
  policy_ids: string[];
  bundle_version: string;
  started: number;
  source: DecisionSource;
  /** The policy module of a local decision (its sha256). */
  module?: string;
  /** Which process took a local module decision: the resident evaluator or the hook (TEMPA-123c). */
  evaluator?: Evaluator;
  /** Why local evaluation did not decide a shell call that then went to the server. */
  localFallback?: LocalFallback | "needs_server";
  /** The call, for an ask's `command_shape` (#679). */
  tool?: NormalisedTool;
}

/** A harness's id for one tool call, as an opaque token: kept only when it looks like one. */
const TOOL_USE_ID = /^[A-Za-z0-9_.:-]{1,128}$/;

/**
 * What an ask adds for the asks report (#679): the call's shape (`command-shape.ts`, never its arguments) and the
 * harness's id for the call, which its own decision on the prompt may carry too. Nothing when it cannot be told.
 */
function askAttributes(ctx: Context, payload: HookPayload, tool: NormalisedTool | undefined) {
  const id = payload.tool_use_id;
  const out: Record<string, string> =
    typeof id === "string" && TOOL_USE_ID.test(id) ? { tool_use_id: id } : {};
  if (!tool) return out;
  try {
    const cwd = resolve(payload.cwd);
    const root = sessionRepos(ctx, payload.session_id)[cwd]?.git?.root;
    return {
      ...out,
      command_shape: commandShape(tool, { cwd, roots: root ? [cwd, root] : [cwd], home: ctx.home }),
    };
  } catch {
    return out; // a shape is telemetry: it never stands in the way of the answer
  }
}

function decisionEvent(
  ctx: Context,
  payload: HookPayload,
  repo: RepoContext,
  attributes: DecisionAttributes,
): void {
  const said = attributes.decision === "deny" || attributes.decision === "ask";
  const reason = said && attributes.toolDetails ? loggedReason(attributes.reason) : undefined;
  const asked = attributes.decision === "ask" ? askAttributes(ctx, payload, attributes.tool) : {};
  emit(
    ctx,
    "policy.decision",
    {
      decision: attributes.decision,
      ...(reason ? { decision_reason: reason } : {}),
      ...asked,
      policy_ids: attributes.policy_ids,
      bundle_version: attributes.bundle_version,
      tool_name: payload.tool_name ?? "",
      latency_ms: Math.max(0, Date.now() - attributes.started),
      source: attributes.source,
      ...(attributes.module ? { policy_module: attributes.module } : {}),
      ...(attributes.evaluator ? { evaluator: attributes.evaluator } : {}),
      ...(attributes.localFallback ? { local_fallback: attributes.localFallback } : {}),
    },
    { sessionId: payload.session_id, repo: repo.repo },
  );
}

/** The repo around the payload's directory, from the session's cache (TEMPA-123c); git only on a miss. */
function sessionRepo(ctx: Context, payload: HookPayload): RepoContext {
  const known = sessionRepos(ctx, payload.session_id)[resolve(payload.cwd)];
  if (known) return known;
  const repo = repoContext(payload.cwd);
  rememberSessionRepo(ctx, payload.session_id, repo);
  return repo;
}

// --- events --------------------------------------------------------------------------------------------

/** In Claude Code the plugin logs in with /tempa:login, which works without a `tempa` on the PATH. */
export function inClaudeCode(message: string): string {
  return message.replace(
    /Run 'tempa login'( again)?\./,
    "Run /tempa:login$1 (or 'tempa login' in a terminal).",
  );
}

const NO_ACCOUNT: AccountClassification = { kind: "unknown", signal: "no_signal" };

/**
 * The tenant's account policy for this session (TEMPA-132): remembers the account kind for the heartbeat,
 * records what tool calls must do in the session state, and returns what to tell the model and the developer.
 */
function accountCheck(
  ctx: Context,
  state: SessionState,
  account: AccountClassification,
  profile: Profile | undefined,
  harness: HarnessId,
): { context: string | null; message: string | null } {
  rememberAccount(ctx, account);
  const check = checkAccount(accountPolicy(profile), account, readAttestation(ctx), harness);
  if (check.enforce) {
    // A resumed or compacted session starts again with the same id: an `ask` already asked stays asked.
    const asked = state.account?.enforce === check.enforce && state.account.asked;
    state.account = { enforce: check.enforce, reason: toolReason(check), ...(asked ? { asked } : {}) };
  } else {
    delete state.account;
  }
  writeSession(ctx, state);
  return { context: check.context, message: check.message };
}

async function onSessionStart(ctx: Context, d: HookDialect, payload: HookPayload): Promise<HookOutput> {
  pruneSessions(ctx);
  rememberRuntime(ctx);
  // Which config folder Claude Code runs with, for the telemetry settings and for a terminal without the variable.
  if (d.harness === "claude-code") rememberClaudeConfig(ctx);
  const versionCheck = d.refreshVersion?.(ctx) ?? Promise.resolve();
  // Another harness's account is not Claude's: it classifies as unknown (signal other_harness).
  const detection = withDeadline(detectAccount(ctx, d.harness), 2000).catch(() => NO_ACCOUNT);
  const repo = repoContext(payload.cwd);
  rememberSessionRepo(ctx, payload.session_id, repo);
  const state = readSession(ctx, payload.session_id);
  writeSession(ctx, state);
  const warnings: string[] = [];
  const nodeMajor = Number(process.versions.node.split(".")[0]);
  if (nodeMajor < 20)
    warnings.push(`Tempa needs Node 20 or newer (running ${process.versions.node}); run 'tempa doctor'.`);

  const cached = cachedProfile(ctx, repo);
  let output: HookOutput;
  let moduleDownload: Promise<unknown> = Promise.resolve();
  try {
    const startedAt = ctx.now();
    const result = await syncProfile(ctx, repo, {
      maxAgeMs: cached ? syncIntervalMs(cached) : 0,
      timeoutMs: SESSION_START_TIMEOUT_MS,
    });
    // The profile's policy module for local evaluation (TEMPA-123b), while the summary is put together; a
    // failure only means the session's shell calls ask /v1/decide.
    moduleDownload = ensureModule(
      ctx,
      result.profile,
      loginForRepo(ctx, repo.key),
      MODULE_DOWNLOAD_TIMEOUT_MS,
    )
      .then(() => pruneModules(ctx))
      .catch(() => undefined);
    // MCP servers the person signs in to themselves and has not yet (TEMPA-283): said once, at the start.
    const signIns = hasPerUser(result.profile)
      ? withDeadline(unconnected(ctx, loginForRepo(ctx, repo.key), SIGN_IN_CHECK_MS), SIGN_IN_CHECK_MS + 300)
          .then((items) => items.map((item) => `Tempa: ${signInNotice(item)}`))
          .catch(() => [] as string[])
      : Promise.resolve([] as string[]);
    const report = d.renderer
      ? renderProfile(repo, result.profile, ctx.now, d.renderer, renderSession(ctx, d.harness))
      : undefined;
    warnings.push(
      ...afterSync(ctx, {
        repo,
        result,
        ...(report ? { report } : {}),
        startedAt,
        ...(cached ? { previousVersion: cached.version } : {}),
        sessionId: payload.session_id,
      }),
    );
    // What changed in permissions, policies, skills and MCP since the developer was last told (TEMPA-213).
    const changes = announceProfileChanges(ctx, repo.key, repo.repo, result.profile);
    if (changes) warnings.push(changes);
    const ambiguous = ambiguityWarning(repo.repo ?? "This repo", result.tenant);
    if (ambiguous) warnings.push(`Tempa: ${ambiguous}`);
    // Strict mode's root rule (TEMPA-290): which tenant's top-level rules apply, and how to change that.
    const rootRule = rootRuleNotice(repo.repo ?? "This directory", result.tenant);
    if (rootRule) warnings.push(`Tempa: ${rootRule} 'tempa doctor' says more.`);
    // The control plane's word on this CLI (TEMPA-114): a notice only, the session works as before.
    const update = rememberedCliUpdate(ctx, loginKey(result.meta.endpoint, result.meta.tenant));
    if (update) warnings.push(updateNotice(update, d.harness));
    const conflicts = report?.conflicts ?? [];
    if (conflicts.length) {
      warnings.push(
        `Tempa skipped ${conflicts.length} file(s): ${conflicts.map((c) => `${c.path} (${c.reason})`).join("; ")}`,
      );
    }
    let offlineSince: string | undefined;
    if (result.remoteError) {
      offlineSince = result.meta.fetched_at;
      const why = result.remoteError.message;
      warnings.unshift(`Tempa offline: using the cached profile from ${offlineSince} (${why}).`);
      recordOffline(ctx, state, "offline_cached", repo.repo, {
        cache_age_seconds: cacheAgeSeconds(ctx, repo),
      });
    }
    let context = profileSummary({
      profile: result.profile,
      rendered: !!report,
      ...(offlineSince ? { offlineSince } : {}),
      layout: d.layout,
    });
    const account = accountCheck(ctx, state, await detection, result.profile, d.harness);
    if (account.context) context = clip(`${account.context}\n\n${context}`, HARD_CAP);
    if (account.message) warnings.push(account.message);
    trackWork(ctx, { sessionId: payload.session_id, repo, profile: result.profile });
    warnings.push(...(await signIns));
    output = d.sessionStart(context, warnings.join(" ") || undefined);
  } catch (err) {
    const message = (err as Error).message;
    const fix =
      err instanceof AuthError
        ? d.loginHint(message)
        : `${NO_PROFILE_REASON}: ${message}. Until a profile is synced, Tempa asks before every tool call that ` +
          `is not a read, and blocks shell commands where it never had a profile. ${NO_PROFILE_FIX}`;
    warnings.unshift(`Tempa: ${fix}`);
    accountCheck(ctx, state, await detection, undefined, d.harness); // no profile, no policy: only remember the kind
    output = d.sessionStart(
      noProfileContext(err instanceof AuthError ? d.notLoggedIn : "control plane unreachable"),
      warnings.join(" "),
    );
  }
  noticeTrail(ctx, d, payload, repo);
  await Promise.all([
    withDeadline(versionCheck, 1600).catch(() => undefined),
    withDeadline(flush(ctx, { timeoutMs: 2000 }), 2500).catch(() => undefined),
    withDeadline(moduleDownload, MODULE_DOWNLOAD_TIMEOUT_MS + 500).catch(() => undefined),
  ]);
  return output;
}

function onUserPromptSubmit(ctx: Context, d: HookDialect, payload: HookPayload): HookOutput {
  const prompt = payload.prompt ?? "";
  const findings = findSecrets(prompt);
  const repo = repoContext(payload.cwd);
  noticeTrail(ctx, d, payload, repo);
  if (findings.length) return d.blockPrompt(blockReason(findings));
  // Only a reference found in the prompt leaves the laptop, never the prompt itself.
  trackWork(ctx, {
    sessionId: payload.session_id,
    repo,
    prompt,
    ...withProfile(cachedProfile(ctx, repo)),
  });
  return undefined;
}

function withProfile(profile: Profile | undefined): { profile?: Profile } {
  return profile ? { profile } : {};
}

/**
 * The account policy's verdict on a tool call (TEMPA-132): `block` denies every call, read-only ones too
 * (their results go to the model as well); `ask` asks once per session. Undefined when it has none.
 */
function accountVerdict(ctx: Context, d: HookDialect, payload: HookPayload): HookOutput | undefined {
  const state = readSession(ctx, payload.session_id);
  const account = state.account;
  if (!account || (account.enforce === "ask" && account.asked)) return undefined;
  const started = Date.now();
  const repo = repoContext(payload.cwd);
  const decision = account.enforce === "block" ? "deny" : "ask";
  if (account.enforce === "ask") {
    state.account = { ...account, asked: true };
    writeSession(ctx, state);
  }
  decisionEvent(ctx, payload, repo, {
    decision,
    policy_ids: ["tempa/account-policy"],
    bundle_version: cachedProfile(ctx, repo)?.version ?? "",
    started,
    source: "local",
    tool: claudeTool(payload, d.tools),
  });
  return d.preToolUse(decision, account.reason);
}

/** Where a file tool call reaches, from the session's directory and the repo root its session start found. */
function fileReach(ctx: Context, payload: HookPayload, tool: NormalisedTool): PathReach {
  const cwd = resolve(payload.cwd);
  const root = sessionRepos(ctx, payload.session_id)[cwd]?.git?.root;
  const roots = [cwd, ...(root ? [root] : [])];
  const paths = toolPaths(tool.name, (tool.input ?? {}) as Record<string, unknown>);
  return pathReach(paths, { cwd, roots, home: ctx.home, tempaHome: ctx.tempaHome });
}

/** The repo's endpoint's web app, from its cached discovery document: no network on the hook's path. */
function webUrl(ctx: Context, repo: RepoContext): string | undefined {
  try {
    return cachedDiscovery(ctx, repoEndpoint(ctx, repo.key))?.document.web_url;
  } catch {
    return undefined; // no endpoint or no cache: the next step names who to ask without a link
  }
}

/** A policy's deny or ask with the next step for the developer (TEMPA-259); anything else as it is. */
function withNextStep(
  ctx: Context,
  decision: Decision,
  repo: RepoContext,
  profile: Profile | undefined,
): HookDecision {
  if (decision.decision !== "deny" && decision.decision !== "ask") return decision;
  const where = { webUrl: webUrl(ctx, repo), node: profile?.node.id };
  return { ...decision, next_step: nextStep(decision.policy_ids, where) };
}

const TEMPA_HOME_REASON =
  "Tempa: Tempa's own folder (~/.tempa: your login tokens and settings) is off limits to the agent.";

function tempaHomeDenied(
  ctx: Context,
  d: HookDialect,
  payload: HookPayload,
  tool: NormalisedTool,
): HookOutput {
  const repo = sessionRepo(ctx, payload);
  decisionEvent(ctx, payload, repo, {
    decision: "deny",
    policy_ids: ["tempa/own-files"],
    bundle_version: cachedProfile(ctx, repo)?.version ?? "",
    started: Date.now(),
    source: "local",
  });
  return d.preToolUse("deny", `${TEMPA_HOME_REASON} (${tool.name})`);
}

async function onPreToolUse(ctx: Context, d: HookDialect, payload: HookPayload): Promise<HookOutput> {
  const verdict = accountVerdict(ctx, d, payload);
  if (verdict) return verdict;
  const tool = claudeTool(payload, d.tools);
  // Fast path: no git, no network. Tempa's own folder is off limits to file tools; a read is let through only
  // inside the session's directory or repo, elsewhere the harness's own prompt decides (TEMPA-223).
  const reach = FILE_KINDS.has(tool.kind) ? fileReach(ctx, payload, tool) : "inside";
  if (reach === "tempa") return tempaHomeDenied(ctx, d, payload, tool);
  if (isReadOnly(d.tools, tool)) {
    if (reach === "outside") return d.preToolUse(undefined);
    return d.preToolUse("allow", `Tempa: ${tool.name} is read-only`);
  }

  const started = Date.now();
  const repo = sessionRepo(ctx, payload);
  const profile = cachedProfile(ctx, repo);
  const local = checkMcp(profileMcp(tool.mcp, profile), profile);
  if (local) {
    decisionEvent(ctx, payload, repo, {
      decision: "deny",
      policy_ids: ["tempa/mcp-allowlist"],
      bundle_version: profile?.version ?? "",
      started,
      source: "local",
    });
    return d.preToolUse("deny", local.reason);
  }

  const answer = (
    policies: Decision,
    attributes: Pick<DecisionAttributes, "source" | "module" | "evaluator" | "localFallback">,
  ) => {
    // The profile's policy exceptions (TEMPA-278), the same rule as the server's: local and remote alike.
    const decision =
      tool.kind === "shell"
        ? waive(policies, profile?.policies.exceptions, shellCommandOf(tool.input ?? {}))
        : policies;
    const toolDetails = profile?.telemetry.log_tool_details ?? false;
    decisionEvent(ctx, payload, repo, { ...decision, started, toolDetails, tool, ...attributes });
    if (decision.decision === "ask" && d.asksItself?.({ ctx, payload, tool, profile, repo }))
      return d.preToolUse(undefined, undefined, decision.guidance);
    return d.respond(withNextStep(ctx, decision, repo, profile), "tool.pre");
  };

  // A shell call is decided on the laptop from the profile's policy module (TEMPA-123b), the way /v1/decide
  // would; the server only sees it when the module cannot answer, or for PyPI data (`uv add`, `pip install`).
  const evaluated =
    profile && tool.kind === "shell"
      ? await localShellDecision(ctx, profile, event(ctx, d, payload, repo, profile))
      : undefined;
  const fromModule = evaluated?.ok
    ? { source: "local" as const, module: evaluated.module, evaluator: evaluated.evaluator }
    : undefined;
  if (evaluated?.ok && fromModule && !evaluated.needsServer) return answer(evaluated.decision, fromModule);
  const localFallback = evaluated ? (evaluated.ok ? "needs_server" : evaluated.fallback) : undefined;

  const state = readSession(ctx, payload.session_id);
  // The repo's login (tenant TEMPA-066, endpoint TEMPA-113), from the cached mapping: no network on this path.
  const login = loginForRepo(ctx, repo.key);
  let failure: Error;
  if (!login) {
    failure = new AuthError("not-logged-in", "Not logged in to Tempa. Run 'tempa login'.");
  } else if (backingOff(ctx, state)) {
    failure = new RateLimited();
  } else {
    try {
      const body = event(ctx, d, payload, repo, profile);
      const budget =
        localFallback === "needs_server"
          ? pypiDecideTimeoutMs(ctx, d.decideTimeoutMs)
          : decideTimeoutMs(ctx, d.decideTimeoutMs);
      const decision = await decide(ctx, body, budget, login);
      return answer(decision, { source: "remote", ...(localFallback ? { localFallback } : {}) });
    } catch (err) {
      failure = err as Error;
      if (isRateLimited(err)) backOff(ctx, state, err);
    }
  }

  // The server would have looked the package up on PyPI; without it, the local answer is what it decides when
  // PyPI cannot be reached, which beats the offline rules.
  if (evaluated?.ok && fromModule) return answer(evaluated.decision, fromModule);

  if (profile) {
    recordOffline(ctx, state, "offline_cached", repo.repo, { cache_age_seconds: cacheAgeSeconds(ctx, repo) });
    const offline = offlineDecision(profile, tool, d.tools, offlineCause(failure));
    decisionEvent(ctx, payload, repo, {
      decision: offline.decision,
      policy_ids: ["tempa/offline"],
      bundle_version: profile.version,
      started,
      source: "offline",
      tool,
      ...(localFallback ? { localFallback } : {}),
    });
    if (offline.decision === "ask" && d.asksItself?.({ ctx, payload, tool, profile, repo }))
      return d.preToolUse(undefined);
    return d.preToolUse(offline.decision, offline.reason);
  }
  // No profile: never fail open (TEMPA-224). Every call asks, or is denied where the tenant's remembered offline
  // default is deny, or for shell on a login that never had a profile.
  if (!state.no_profile_asked) {
    state.no_profile_asked = true;
    writeSession(ctx, state);
    recordOffline(ctx, state, "offline_no_profile", repo.repo);
  }
  const call = {
    kind: tool.kind,
    loggedIn: !!login,
    ...withFailMode(login ? rememberedFailMode(ctx, loginKey(login.endpoint, login.tenant)) : undefined),
  };
  const decision = noProfileDecision(call);
  decisionEvent(ctx, payload, repo, {
    decision,
    policy_ids: ["tempa/no-profile"],
    bundle_version: "",
    started,
    source: "offline",
    tool,
  });
  if (decision === "ask" && d.asksItself?.({ ctx, payload, tool, profile, repo }))
    return d.preToolUse(undefined);
  const reason =
    failure instanceof AuthError && failure.kind !== "not-logged-in"
      ? `${NO_PROFILE_REASON} (${failure.message})`
      : noProfileReason(offlineCause(failure));
  return d.preToolUse(decision, noProfileMessage(reason, decision, call));
}

function withFailMode(failMode: RememberedFailMode | undefined): { failMode?: RememberedFailMode } {
  return failMode ? { failMode } : {};
}

async function onPostToolUse(ctx: Context, d: HookDialect, payload: HookPayload): Promise<HookOutput> {
  const classified = claudeTool(payload, d.tools);
  if (isReadOnly(d.tools, classified)) return undefined;
  const tool = classified.name;
  // Asked again after a tool, which may have changed the remote; PreToolUse then finds it in the session's cache
  const repo = repoContext(payload.cwd);
  rememberSessionRepo(ctx, payload.session_id, repo);
  const profile = cachedProfile(ctx, repo);
  // A tool may have switched branch (git checkout), set the work item or step (mcp__tempa__work_*), or give
  // the step away (tests, a PR).
  trackWork(ctx, {
    sessionId: payload.session_id,
    repo,
    ...withProfile(profile),
    tool: { name: tool, input: payload.tool_input },
  });
  const login = loginForRepo(ctx, repo.key);
  // The decision trail (#678): a pull request created, or a push to one, queues an upload in the background.
  noticeToolCall(ctx, { payload, tool: classified, harness: d.harness, repo, profile, login });
  // Only a file edit can get guidance after the fact; for any other tool /v1/decide answers defer, so the call
  // would only make the agent wait.
  if (!POST_GUIDANCE_KINDS.has(classified.kind)) return undefined;
  if (!login || backingOff(ctx, readSession(ctx, payload.session_id))) return undefined;
  try {
    const body = event(ctx, d, payload, repo, profile);
    return d.respond(await decide(ctx, body, decideTimeoutMs(ctx, d.decideTimeoutMs), login), "tool.post");
  } catch (err) {
    if (isRateLimited(err)) backOff(ctx, readSession(ctx, payload.session_id), err);
    return undefined; // the tool already ran; guidance is best effort
  }
}

export interface Heartbeat {
  cli_version: string;
  harness: string;
  harness_version: string;
  os: string;
  profile_version: string | null;
  cache_age_seconds: number | null;
  /** The account kind of the last session and what it is based on (TEMPA-132); never who the account is. */
  account_kind: AccountKind | null;
  account_signal: string | null;
  /** `tempa attest --no-training`: when, and with which CLI; null when there is none. */
  training_attestation: { attested_at: string; cli_version: string } | null;
  /** Which installation of the CLI this is (`installation.ts`); absent when it cannot be kept. */
  installation_id?: string;
}

async function onStop(ctx: Context, d: HookDialect, payload: HookPayload): Promise<HookOutput> {
  // Ship spooled Tempa events, and send a heartbeat at most every 10 minutes.
  const repo = repoContext(payload.cwd);
  trackWork(ctx, { sessionId: payload.session_id, repo, ...withProfile(cachedProfile(ctx, repo)) });
  noticeTrail(ctx, d, payload, repo);
  const flushing = withDeadline(flush(ctx, { timeoutMs: 2000 }), 2500).catch(() => undefined);
  await heartbeat(ctx, d, payload);
  await flushing;
  return undefined;
}

function accountFields(
  ctx: Context,
): Pick<Heartbeat, "account_kind" | "account_signal" | "training_attestation"> {
  const seen = lastAccount(ctx);
  const attestation = readAttestation(ctx);
  return {
    account_kind: seen?.kind ?? null,
    account_signal: seen?.signal ?? null,
    training_attestation: attestation
      ? { attested_at: attestation.attested_at, cli_version: attestation.cli_version }
      : null,
  };
}

async function heartbeat(ctx: Context, d: HookDialect, payload: HookPayload): Promise<void> {
  const repo = repoContext(payload.cwd);
  // Each login's device beats on its own (TEMPA-066, TEMPA-113): the one the repo uses, at most every 10
  // minutes. The default endpoint's logins keep their tenant as the key; another endpoint's add it.
  const login = loginForRepo(ctx, repo.key);
  const creds = login ? loadCredentials(ctx, login.tenant, login.endpoint) : undefined;
  if (!login || !creds) return;
  const tenant = tenantOf(creds);
  const home = login.endpoint === defaultEndpoint(ctx);
  const key = home ? tenant : `${tenant}@${login.endpoint}`;
  const state = readState(ctx);
  const when =
    state.heartbeats?.[key] ?? (home && tenant === defaultTenant(ctx) ? state.last_heartbeat_at : undefined);
  const last = when ? Date.parse(when) : 0;
  if (ctx.now() - last < HEARTBEAT_EVERY_MS) return;
  let profileVersion: string | null = null;
  let cacheAge: number | null = null;
  try {
    const cached = loadVerifiedCache(ctx, repoEndpoint(ctx, repo.key), repo.key);
    if (cached) {
      profileVersion = cached.profile.version;
      cacheAge = Math.max(0, Math.round((ctx.now() - Date.parse(cached.meta.fetched_at)) / 1000));
    }
  } catch {
    // no cache
  }
  const body: Heartbeat = {
    cli_version: VERSION,
    harness: d.harness,
    harness_version: d.version(ctx),
    os: ctx.platform,
    profile_version: profileVersion,
    cache_age_seconds: cacheAge,
    ...accountFields(ctx),
    installation_id: installationId(ctx),
  };
  updateState(ctx, { heartbeats: { ...state.heartbeats, [key]: new Date(ctx.now()).toISOString() } });
  try {
    const res = await withDeadline(
      authedRequest(ctx, "/heartbeat", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
        timeoutMs: 1500,
        tenant,
        endpoint: login.endpoint,
      }),
      1500,
    );
    rememberCliUpdate(ctx, loginKey(login.endpoint, tenant), res.headers);
  } catch {
    // the next Stop tries again after the interval
  }
}

/** Tell the decision trail what this event says about the session: a local note, never on a tool call's path. */
function noticeTrail(ctx: Context, d: HookDialect, payload: HookPayload, repo: RepoContext): void {
  const login = loginForRepo(ctx, repo.key);
  noticeSession(ctx, { payload, harness: d.harness, repo, profile: cachedProfile(ctx, repo), login });
}

function onSessionEnd(ctx: Context, d: HookDialect, payload: HookPayload): HookOutput {
  // 1.5 s budget for all SessionEnd hooks: no network here, only local cleanup.
  noticeTrail(ctx, d, payload, sessionRepo(ctx, payload));
  endSession(ctx, payload.session_id);
  return undefined;
}

/** Claude Code's dialect: its tool names and output formats, as before TEMPA-160. */
export const CLAUDE_CODE_HOOK: HookDialect = {
  harness: "claude-code",
  tools: CLAUDE_CODE_TOOLS,
  version: harnessVersion,
  refreshVersion: refreshClaudeVersion,
  decideTimeoutMs: DEFAULT_DECIDE_TIMEOUT_MS,
  preToolUse,
  respond,
  sessionStart,
  blockPrompt,
  loginHint: inClaudeCode,
  notLoggedIn: "not logged in: /tempa:login fixes it",
  renderer: claudeCodeRenderer,
  layout: CLAUDE_CODE_LAYOUT,
};

/** One hook event, in Claude Code's payload shape, answered in the dialect's format. */
export async function handleHook(
  hookCtx: Context,
  payload: HookPayload,
  d: HookDialect,
): Promise<HookOutput> {
  // Every event this hook spools carries its harness, so telemetry can split per harness (TEMPA-136).
  const ctx: Context = { ...hookCtx, harness: d.harness };
  // Only the decision trail wants to know: the subagent's work is in a transcript of its own.
  if (payload.hook_event_name === "SubagentStop") noticeTrail(ctx, d, payload, sessionRepo(ctx, payload));
  if (!isKnownEvent(payload.hook_event_name)) return undefined;
  switch (payload.hook_event_name) {
    case "SessionStart":
      return onSessionStart(ctx, d, payload);
    case "UserPromptSubmit":
      return onUserPromptSubmit(ctx, d, payload);
    case "PreToolUse":
      return onPreToolUse(ctx, d, payload);
    case "PostToolUse":
      return onPostToolUse(ctx, d, payload);
    case "Stop":
      return onStop(ctx, d, payload);
    case "SessionEnd":
      return onSessionEnd(ctx, d, payload);
  }
}

export function handleClaudeCodeHook(ctx: Context, payload: HookPayload): Promise<HookOutput> {
  return handleHook(ctx, payload, CLAUDE_CODE_HOOK);
}

export type { SessionState };
