// The hook's half of the session trails (docs/telemetry.md "Decision trail"): a small file that says what
// happened, and a detached `tempa trail upload` that does the work. No transcript is read, nothing is sent, and
// nothing here can change or delay a hook's answer beyond a few file operations: every failure is swallowed.
import { statSync } from "node:fs";

import type { Context } from "../context.js";
import type { Profile } from "../generated/index.js";
import type { HookPayload } from "../harness/claude-code.js";
import { readSession } from "../hook/state.js";
import type { RepoContext } from "../sync.js";
import type { RepoLogin } from "../tenants.js";
import type { Spawner } from "./capture.js";
import { detached, startUploader, trailEnabled } from "./capture.js";
import { userOf } from "./send.js";
import type { Notice, NoticeKind } from "./store.js";
import { addNotice, loginId, notices, readSessionFile, waiting } from "./store.js";

/** The hook events that say something about a session's transcript. */
const KINDS: Record<string, NoticeKind> = {
  SessionStart: "start",
  UserPromptSubmit: "prompt",
  Stop: "turn",
  SubagentStop: "agent",
  SessionEnd: "end",
};
/** The sources of a session start that say the transcript is a new one. */
const FRESH = new Set(["startup", "new", "clear"]);
const MAX_SESSION_ID = 200;

export interface SeenEvent {
  payload: HookPayload;
  harness: string;
  repo: RepoContext;
  profile: Profile | undefined;
  login: RepoLogin | undefined;
}

/**
 * The session a payload belongs to. On an event inside a Copilot subagent `session_id` is the subagent's own; its
 * transcript, or else `parent_session_id`, names the session.
 */
function sessionOf(payload: HookPayload): string {
  const copilot = /[\\/]session-state[\\/]([^\\/]+)[\\/]events\.jsonl$/.exec(payload.transcript_path ?? "");
  return copilot?.[1] ?? payload.parent_session_id ?? payload.session_id;
}

function sizeOf(path: string): number {
  try {
    return statSync(path).size;
  } catch {
    return 0; // not written yet
  }
}

function transcriptOf(payload: HookPayload): Pick<Notice, "transcript" | "size"> | undefined {
  const transcript = payload.transcript_path;
  if (!transcript) return {};
  // Parts need a transcript in lines: not a JSON document that is rewritten whole (Gemini CLI).
  return /\.jsonl$/i.test(transcript) ? { transcript, size: sizeOf(transcript) } : undefined;
}

function agentOf(payload: HookPayload): Pick<Notice, "agent"> {
  const { agent_id: id, agent_type: type, agent_transcript_path: transcript } = payload;
  if (!id || !transcript || !/\.jsonl$/i.test(transcript)) return {};
  return { agent: { id, ...(type ? { type } : {}), transcript } };
}

function noticeOf(ctx: Context, seen: SeenEvent): Notice | undefined {
  const { payload, repo, profile, login } = seen;
  const event = KINDS[payload.hook_event_name];
  // Without a profile or a login it is not known whether the trail is on: then nothing is captured.
  if (!event || !profile || !login) return undefined;
  const session_id = sessionOf(payload);
  const transcript = transcriptOf(payload);
  if (!transcript || session_id.length > MAX_SESSION_ID) return undefined;
  const on = trailEnabled(profile);
  const known = readSessionFile(ctx, session_id);
  // Off matters only to a session that has something captured, or noted and not worked yet.
  if (!on && !known && !noted(ctx, session_id)) return undefined;
  const user = userOf(ctx, login);
  if (event === "prompt" && on && known) {
    const track = known.active === loginId(login, user) ? known.tracks[known.active] : undefined;
    if (track && !track.paused) return undefined; // nothing new to say
  }
  // The end of a subagent is not the session's end.
  const kind = event === "end" && session_id !== payload.session_id ? "turn" : event;
  const { work, branch } = readSession(ctx, payload.session_id);
  return {
    kind: on ? kind : "off",
    at: ctx.now(),
    session_id,
    harness: seen.harness,
    login,
    ...(user ? { user } : {}),
    ...transcript,
    ...(kind === "start" ? { fresh: FRESH.has(payload.source ?? "") } : {}),
    ...(kind === "end" && payload.reason ? { reason: payload.reason } : {}),
    ...agentOf(payload),
    place: {
      repo: repo.remote,
      repo_key: repo.key,
      root: repo.git?.root ?? repo.dir,
      profile_version: profile.version,
      ...(branch ? { branch } : {}),
      ...(work ? { work_item: work.key } : {}),
    },
  };
}

function noted(ctx: Context, sessionId: string): boolean {
  return notices(ctx).some(({ notice }) => notice?.session_id === sessionId);
}

/** Whether a session start finds something an earlier session could not finish or deliver. */
function leftOver(ctx: Context): boolean {
  return notices(ctx).length > 1 || waiting(ctx).parts > 0;
}

/**
 * Note down what a hook event says about its session, and start the worker when there is something to read or to
 * send. Never throws, and prints nothing. Returns the notice's kind.
 */
export function noticeSession(
  ctx: Context,
  seen: SeenEvent,
  spawner: Spawner = detached,
): NoticeKind | undefined {
  try {
    const notice = noticeOf(ctx, seen);
    if (notice) addNotice(ctx, notice);
    const reads = notice?.kind === "turn" || notice?.kind === "agent" || notice?.kind === "end";
    const starts = seen.payload.hook_event_name === "SessionStart";
    if (reads || notice?.kind === "off" || (starts && leftOver(ctx))) startUploader(ctx, spawner);
    return notice?.kind;
  } catch {
    return undefined;
  }
}
