// One deadline for the whole hook process (#592). A harness that times a hook out lets the tool call run (Codex,
// Copilot, Gemini; Antigravity's docs say the same), so a hook that is still busy near its manifest's timeout
// answers deny itself: git, a token refresh, /v1/decide and a duplicate run's wait all end inside it.
import type { HarnessId, HookOutput } from "../harness/adapter.js";

/**
 * Each harness's hook timeouts as its plugin's manifest sets them, in ms, by Tempa's (Claude Code's) event names.
 * test/hook-deadline.test.ts reads the manifests, so the two cannot drift apart. No entry: no timeout in the
 * manifest, and nothing on that event's path that can hang (Claude Code's SessionEnd).
 */
export const HOOK_TIMEOUTS_MS: Record<HarnessId, Readonly<Record<string, number>>> = {
  "claude-code": {
    SessionStart: 15_000,
    UserPromptSubmit: 5_000,
    PreToolUse: 10_000,
    PostToolUse: 10_000,
    Stop: 5_000,
    SubagentStop: 5_000,
  },
  codex: {
    SessionStart: 15_000,
    UserPromptSubmit: 5_000,
    PreToolUse: 10_000,
    PostToolUse: 5_000,
    Stop: 5_000,
    SessionEnd: 3_000,
  },
  "gemini-cli": {
    SessionStart: 15_000,
    UserPromptSubmit: 5_000,
    PreToolUse: 10_000,
    PostToolUse: 5_000,
    Stop: 5_000,
    SessionEnd: 5_000,
  },
  // The plugin's hooks and the Copilot cloud agent's preToolUse (cloud-agent/bundle.ts).
  copilot: {
    SessionStart: 15_000,
    UserPromptSubmit: 10_000,
    PreToolUse: 10_000,
    PostToolUse: 10_000,
    Stop: 10_000,
    SessionEnd: 10_000,
  },
  antigravity: {
    SessionStart: 15_000,
    UserPromptSubmit: 5_000,
    "Antigravity:PreInvocation": 5_000,
    PreToolUse: 10_000,
    PostToolUse: 5_000,
    Stop: 5_000,
  },
};

/**
 * The share of the manifest's timeout a hook may use, counted from the process's start. The rest covers the
 * launcher, the exit (endProcess in exit.ts, 1.3 s at most) and a busy machine.
 */
export const DEADLINE_SHARE = 0.7;

/** The events whose answer can stop something (a tool call, a prompt): these fail closed at the deadline. */
export const GATES: ReadonlySet<string> = new Set(["PreToolUse", "UserPromptSubmit"]);

export interface HookDeadline {
  /** Milliseconds from the process's start. */
  ms: number;
  /** Whether the event is a gate: it is denied at the deadline instead of left without an answer. */
  gate: boolean;
}

/** The deadline of one hook event; undefined where the manifest sets no timeout. */
export function hookDeadline(harness: HarnessId, event: string): HookDeadline | undefined {
  const timeout = HOOK_TIMEOUTS_MS[harness][event];
  if (timeout === undefined) return undefined;
  return { ms: Math.floor(timeout * DEADLINE_SHARE), gate: GATES.has(event) };
}

/** The hook had no answer by its deadline. */
export class HookDeadlineError extends Error {
  constructor(
    ms: number,
    readonly gate: boolean,
  ) {
    super(`no answer within ${ms} ms of the hook's start`);
  }
}

/**
 * `work`'s answer, or a HookDeadlineError at `endBy` (epoch ms). A gate whose deadline has already passed is not
 * started at all: it is refused at once.
 */
export async function byDeadline(
  work: () => Promise<HookOutput>,
  endBy: number,
  deadline: HookDeadline,
): Promise<HookOutput> {
  const left = endBy - Date.now();
  if (left <= 0 && deadline.gate) throw new HookDeadlineError(deadline.ms, true);
  let timer: NodeJS.Timeout | undefined;
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new HookDeadlineError(deadline.ms, deadline.gate)), Math.max(0, left));
  });
  try {
    return await Promise.race([work(), late]);
  } finally {
    clearTimeout(timer);
  }
}
