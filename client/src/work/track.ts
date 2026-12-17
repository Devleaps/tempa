// Which issue or story a session works on and in which SDLC step, and the `work.item` / `work.step` events
// when that changes (TEMPA-033, TEMPA-034). Work item sources, strongest first: explicit (`tempa work start`,
// the MCP tool), the prompt, the branch name. Steps: reported by a skill (`work_step`), else inferred from
// tool calls with the profile's step rules.
import { createHash } from "node:crypto";
import { join } from "node:path";

import type { Context } from "../context.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import type { Profile } from "../generated/index.js";
import { currentBranch } from "../git.js";
import type { CurrentStep, CurrentWork, SessionState, WorkSource } from "../hook/state.js";
import { readSession, writeSession } from "../hook/state.js";
import type { RepoContext } from "../sync.js";
import type { AttributeValue } from "../telemetry/events.js";
import { emit } from "../telemetry/events.js";
import type { WorkRef } from "./references.js";
import { findInBranch, findInText, matchersOf } from "./references.js";
import type { StepRef } from "./steps.js";
import { inferStep, stepLabel } from "./steps.js";

/** The explicit work item and step of a repo, shared by every session in it; `cleared_at` once stopped. */
interface ExplicitFile {
  work?: CurrentWork;
  cleared_at?: string;
  step?: StepRef & { at: string };
}

function explicitPath(ctx: Context, repo: RepoContext): string {
  const id = createHash("sha256").update(repo.key).digest("hex").slice(0, 32);
  return join(ctx.tempaHome, "work", `${id}.json`);
}

function readExplicit(ctx: Context, repo: RepoContext): ExplicitFile {
  return readJsonLenient<ExplicitFile>(explicitPath(ctx, repo)) ?? {};
}

function current(ref: WorkRef, source: WorkSource, at: string, title?: string): CurrentWork {
  return { ...ref, ...(title ? { title } : {}), source, at };
}

function emitWork(
  ctx: Context,
  repo: RepoContext,
  work: CurrentWork | undefined,
  options: { sessionId?: string; previous?: CurrentWork; branch?: string | null } = {},
): void {
  const attributes: Record<string, AttributeValue> = work
    ? {
        key: work.key,
        tracker: work.tracker,
        source: work.source,
        ...(work.url ? { url: work.url } : {}),
        ...(work.title ? { title: work.title } : {}),
      }
    : { key: "", source: "explicit", cleared: true };
  if (options.branch) attributes.branch = options.branch;
  if (options.previous) attributes.previous_key = options.previous.key;
  emit(ctx, "work.item", attributes, {
    ...(options.sessionId ? { sessionId: options.sessionId } : {}),
    repo: repo.repo,
  });
}

/** `tempa work start` and the MCP tool: this repo's sessions now work on `ref`. */
export function startWork(ctx: Context, repo: RepoContext, ref: WorkRef, title?: string): CurrentWork {
  const work = current(ref, "explicit", new Date(ctx.now()).toISOString(), title);
  writeJsonAtomic(explicitPath(ctx, repo), { work } satisfies ExplicitFile, { dirMode: 0o700 });
  emitWork(ctx, repo, work);
  return work;
}

/** `tempa work stop`: the explicit item is done. Sessions drop it at their next hook event. */
export function stopWork(ctx: Context, repo: RepoContext): CurrentWork | undefined {
  const { work } = readExplicit(ctx, repo);
  const cleared: ExplicitFile = { cleared_at: new Date(ctx.now()).toISOString() };
  writeJsonAtomic(explicitPath(ctx, repo), cleared, { dirMode: 0o700 });
  if (work) emitWork(ctx, repo, undefined, { previous: work });
  return work;
}

/** The work_step tool: a skill says which step the work in this repo is in. Sessions follow at their next hook. */
export function reportStep(ctx: Context, repo: RepoContext, ref: StepRef): void {
  const file = readExplicit(ctx, repo);
  const step = { ...ref, at: new Date(ctx.now()).toISOString() };
  writeJsonAtomic(explicitPath(ctx, repo), { ...file, step } satisfies ExplicitFile, { dirMode: 0o700 });
}

/** The session's step after this event, or undefined for no change. Pure. */
export function nextStep(
  current: CurrentStep | undefined,
  inputs: { reported?: StepRef & { at: string }; inferred?: StepRef; now: string },
): CurrentStep | undefined {
  const same = (ref: StepRef) =>
    !!current && current.step === ref.step && (current.sub_step ?? null) === (ref.sub_step ?? null);
  const reported = inputs.reported;
  if (reported && (!current || Date.parse(reported.at) > Date.parse(current.at))) {
    const { at, ...ref } = reported;
    return { ...ref, source: "skill", at };
  }
  if (inputs.inferred && !same(inputs.inferred))
    return { ...inputs.inferred, source: "inferred", at: inputs.now };
  return undefined;
}

export function explicitWork(ctx: Context, repo: RepoContext): CurrentWork | undefined {
  return readExplicit(ctx, repo).work;
}

function newer(at: string | undefined, than: CurrentWork | undefined): boolean {
  return !!at && (!than || Date.parse(at) > Date.parse(than.at));
}

/** The session's work item after this event, or `undefined` for no change. Pure apart from the inputs. */
export function nextWork(
  state: Pick<SessionState, "work" | "branch">,
  inputs: {
    explicit: ExplicitFile;
    prompt?: string;
    branch: string | null | undefined;
    repo: string | null;
    profile?: Profile;
    now: string;
  },
): { work: CurrentWork | null; branch: string | null | undefined } | undefined {
  const matchers = matchersOf(inputs.profile);
  const branchChanged = inputs.branch !== undefined && inputs.branch !== state.branch;
  const candidates: CurrentWork[] = [];

  const { work: explicit, cleared_at } = inputs.explicit;
  if (explicit && newer(explicit.at, state.work)) candidates.push(explicit);
  if (inputs.prompt) {
    const ref = findInText(inputs.prompt, matchers);
    if (ref) candidates.push(current(ref, "prompt", inputs.now));
  }
  if (branchChanged && inputs.branch) {
    const ref = findInBranch(inputs.branch, inputs.repo, matchers);
    if (ref) candidates.push(current(ref, "branch", inputs.now));
  }

  const chosen = candidates[0];
  const same = chosen && state.work && chosen.key === state.work.key && chosen.url === state.work.url;
  if (chosen && !same) return { work: chosen, branch: inputs.branch };
  if (state.work?.source === "explicit" && newer(cleared_at, state.work))
    return { work: null, branch: inputs.branch };
  return branchChanged ? { work: state.work ?? null, branch: inputs.branch } : undefined;
}

/**
 * Update the session's work item from the explicit item of the repo, the prompt (when given) and the branch,
 * and spool a `work.item` event when it changed. Never throws: work tracking must not break a hook.
 */
export function trackWork(
  ctx: Context,
  options: {
    sessionId: string;
    repo: RepoContext;
    profile?: Profile;
    prompt?: string;
    /** The tool call of a PostToolUse, for step inference. */
    tool?: { name: string; input: unknown };
  },
): void {
  try {
    const state = readSession(ctx, options.sessionId);
    const root = options.repo.git?.root ?? options.repo.dir;
    const branch = currentBranch(root);
    const explicit = readExplicit(ctx, options.repo);
    const now = new Date(ctx.now()).toISOString();
    const stepChanged = trackStep(ctx, options, state, explicit, root, now);
    const next = nextWork(state, {
      explicit,
      ...(options.prompt ? { prompt: options.prompt } : {}),
      branch,
      repo: options.repo.repo,
      ...(options.profile ? { profile: options.profile } : {}),
      now,
    });
    if (!next) {
      if (stepChanged) writeSession(ctx, state);
      return;
    }
    const previous = state.work;
    const changed = (next.work?.key ?? null) !== (previous?.key ?? null) || next.work?.url !== previous?.url;
    if (next.work) state.work = next.work;
    else delete state.work;
    if (next.branch !== undefined) state.branch = next.branch;
    writeSession(ctx, state);
    if (changed) {
      emitWork(ctx, options.repo, next.work ?? undefined, {
        sessionId: options.sessionId,
        ...(previous ? { previous } : {}),
        ...(next.branch !== undefined ? { branch: next.branch } : {}),
      });
    }
  } catch {
    // best effort
  }
}

/** Update the session's step; spools `work.step` when it changed. True when the state needs writing. */
function trackStep(
  ctx: Context,
  options: {
    sessionId: string;
    repo: RepoContext;
    profile?: Profile;
    tool?: { name: string; input: unknown };
  },
  state: SessionState,
  explicit: ExplicitFile,
  root: string,
  now: string,
): boolean {
  const inferred = options.tool
    ? inferStep(options.profile, options.tool.name, options.tool.input, root)
    : undefined;
  const step = nextStep(state.step, {
    ...(explicit.step ? { reported: explicit.step } : {}),
    ...(inferred ? { inferred } : {}),
    now,
  });
  if (!step) return false;
  const previous = state.step;
  state.step = step;
  if (previous && stepLabel(previous) === stepLabel(step)) return true;
  emit(
    ctx,
    "work.step",
    {
      step: step.step,
      source: step.source,
      ...(step.sub_step ? { sub_step: step.sub_step } : {}),
      ...(state.work ? { key: state.work.key } : {}),
      ...(previous ? { previous_step: stepLabel(previous) } : {}),
    },
    { sessionId: options.sessionId, repo: options.repo.repo },
  );
  return true;
}
