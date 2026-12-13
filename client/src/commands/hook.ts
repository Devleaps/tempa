import { resolve } from "node:path";
import { setFlagsFromString } from "node:v8";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { BundleError, parseBundleKey } from "../cloud-agent/bundle.js";
import { handleCloudAgentHook, loadBundle } from "../cloud-agent/hook.js";
import type { Context } from "../context.js";
import type { HookOutput } from "../harness/adapter.js";
import type { CopilotPayload } from "../harness/copilot.js";
import { parseCopilotPayload } from "../harness/copilot.js";
import { HarnessNotSupported, harnessIds, lookupHarness } from "../harness/registry.js";
import { setGitDeadline } from "../git.js";
import type { HookDeadline } from "../hook/deadline.js";
import { GATES, HookDeadlineError, byDeadline, hookDeadline } from "../hook/deadline.js";

/**
 * Answer within the event's deadline (#592): the handler sees it as `ctx.deadlineAt`, git calls are cut off at
 * it, and at the deadline itself the hook stops waiting (HookDeadlineError).
 */
async function inTime(
  ctx: Context,
  started: number,
  deadline: HookDeadline | undefined,
  answer: (ctx: Context) => Promise<HookOutput>,
): Promise<HookOutput> {
  if (!deadline) return answer(ctx);
  const endBy = started + deadline.ms;
  setGitDeadline(endBy);
  try {
    return await byDeadline(() => answer({ ...ctx, deadlineAt: endBy }), endBy, deadline);
  } finally {
    // Past the deadline the cut-off stays: work the hook gave up on must not hold up the process's exit.
    if (Date.now() < endBy) setGitDeadline(undefined);
  }
}

/**
 * Fail closed (TEMPA-004 spike): an intended answer is one complete JSON object on stdout with exit 0, or
 * nothing. Any unexpected error prints nothing on stdout, a reason on stderr, and exits 2, which blocks
 * PreToolUse and UserPromptSubmit. A known harness without an adapter yet fails closed the same way. A harness
 * that ignores exit codes (Antigravity) gets its adapter's `fail` answer, a deny, with exit 0 instead.
 */
export async function hook(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["harness", "event", "bundle", "bundle-key"]);
  // A hook process lives for one event: V8's optimising tier for the policy module and the bash grammar would
  // only hold up its exit (~75 ms after the answer, TEMPA-122). Liftoff code is fast enough for one decision.
  setFlagsFromString("--liftoff-only");
  const known = harnessIds().join(", ");
  const harness = stringOption(args, "harness");
  // Copilot's camelCase payloads do not name their event, so its hooks pass it (TEMPA-160).
  const event = stringOption(args, "event");
  // The Copilot cloud agent's committed bundle (TEMPA-163): decide from it, offline
  const bundle = stringOption(args, "bundle");
  if (!harness) throw new UsageError(`tempa hook needs --harness (known: ${known})`);
  const entry = lookupHarness(harness);
  if (!entry) throw new UsageError(`Unknown harness: ${harness} (known: ${known})`);
  if (bundle !== undefined && harness !== "copilot")
    throw new UsageError("tempa hook --bundle is for the Copilot cloud agent (--harness copilot)");
  // The deadline counts from the process's start, so the launcher and Node's start count too (#592).
  const started = ctx.startedAt ?? Date.now();
  // A harness that ignores a failing hook's exit code gets the block as its own answer (TEMPA-178).
  const fail = bundle === undefined ? entry.adapter?.fail : undefined;
  let out: string | undefined;
  // Claude Code's gates get `{}` for "no opinion" instead of nothing (never an allow, TEMPA-213): an answer the
  // launcher can pass on if the process then crashes at exit (fix/windows-exit-crash).
  let neutralAnswer = false;
  try {
    const stdin = await ctx.readStdin();
    let output: HookOutput;
    if (bundle !== undefined) {
      // The signing key the hooks file pins (TEMPA-226); a hooks file without one is from before signed bundles.
      const pinned = stringOption(args, "bundle-key");
      if (!pinned)
        throw new BundleError(
          "no --bundle-key: this repo's Tempa files predate signed bundles; run 'tempa copilot cloud-agent enable' again",
        );
      const payload: CopilotPayload = parseCopilotPayload(stdin, event ? { event } : {});
      const loaded = loadBundle(
        ctx,
        resolve(ctx.cwd, bundle),
        parseBundleKey(pinned),
        payload.hook.session_id,
      );
      const deadline = hookDeadline("copilot", payload.hook.hook_event_name);
      output = await inTime(ctx, started, deadline, (c) => handleCloudAgentHook(c, payload, loaded));
    } else {
      const adapter = entry.adapter;
      if (!adapter) throw new HarnessNotSupported(entry.descriptor);
      const payload = adapter.parsePayload(stdin, event ? { event } : {});
      const deadline = hookDeadline(entry.descriptor.id, adapter.hookEvent(payload));
      neutralAnswer = entry.descriptor.id === "claude-code" && GATES.has(adapter.hookEvent(payload));
      output = await inTime(ctx, started, deadline, (c) => adapter.handle(c, payload));
    }
    out = output === undefined ? undefined : JSON.stringify(output);
  } catch (err) {
    // An event that cannot stop anything is left without an answer at its deadline: exit 2 would, for example,
    // keep Claude Code from stopping.
    if (err instanceof HookDeadlineError && !err.gate) {
      ctx.io.stderr(`tempa: hook gave up (${err.message})`);
      // A harness that wants JSON for every answer (Antigravity) gets the one that changes nothing.
      if (fail) ctx.io.stdout("{}");
      return 0;
    }
    const message = `hook failed (${(err as Error).message}); blocking (fail closed)`;
    ctx.io.stderr(`tempa: ${message}`);
    if (!fail) return 2;
    ctx.io.stdout(JSON.stringify(fail(message, event ? { event } : {})));
    return 0;
  }
  if (out === undefined && neutralAnswer) out = "{}";
  if (out !== undefined) ctx.io.stdout(out);
  return 0;
}
