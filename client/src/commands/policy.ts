// `tempa policy parse|check COMMAND` (TEMPA-123b): what local evaluation makes of a shell command on this device,
// without running it. `parse` prints the tree the policies read; `check` decides it from the cached profile's
// policy module, as the hook would before a shell call. `tempa policy serve` is the resident evaluator the hook
// starts in the background (TEMPA-123c); nobody needs to run it by hand.
import { resolve } from "node:path";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import type { TempaEvent } from "../generated/index.js";
import { bashParser } from "../policy/grammar.js";
import { localShellDecision } from "../policy/local.js";
import { ParseError, parseCommand } from "../policy/parser.js";
import { residentEnabled, serve } from "../policy/resident.js";
import { NoProfileError, loadVerifiedCache, repoContext } from "../sync.js";
import { repoEndpoint } from "../tenants.js";

const USAGE = "tempa policy parse|check [--repo PATH] COMMAND (quote the command, or put it after --)";

export async function policy(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["repo"]);
  const [sub, ...words] = args.positionals;
  // The resident evaluator (TEMPA-123c), started by the hook; it keeps the process alive until it is idle.
  if (sub === "serve" && !words.length) {
    if (!residentEnabled(ctx)) throw new UsageError("the resident evaluator is off on this machine");
    await serve(ctx);
    return 0;
  }
  const command = words.join(" ");
  if ((sub !== "parse" && sub !== "check") || !command.trim()) throw new UsageError(USAGE);

  if (sub === "parse") {
    try {
      ctx.io.stdout(JSON.stringify(parseCommand(await bashParser(), command), null, 2));
      return 0;
    } catch (err) {
      if (!(err instanceof ParseError)) throw err;
      ctx.io.stdout(`Does not parse (${err.message}): no policy decides it, the profile's default does.`);
      return 1;
    }
  }

  const dir = resolve(stringOption(args, "repo") ?? ctx.cwd);
  const repo = repoContext(dir);
  const cached = loadVerifiedCache(ctx, repoEndpoint(ctx, repo.key), repo.key);
  if (!cached) throw new NoProfileError("No valid cached profile for this repo. Run 'tempa sync'.");
  const event: TempaEvent = {
    type: "tool.pre",
    harness: "claude-code",
    harness_version: "unknown",
    session_id: "tempa-policy-check",
    cwd: dir,
    repo: repo.repo,
    tool: { name: "Bash", kind: "shell", input: { command } },
  };
  const result = await localShellDecision(ctx, cached.profile, event);
  if (!result.ok) {
    const detail = result.detail ? `: ${result.detail}` : "";
    ctx.io.stdout(`Not decided on this device (${result.fallback}${detail}); the hook asks /v1/decide.`);
    return 1;
  }
  ctx.io.stdout(
    JSON.stringify(
      { ...result.decision, policy_module: result.module, evaluator: result.evaluator },
      null,
      2,
    ),
  );
  if (result.needsServer)
    ctx.io.stdout(
      "The hook asks /v1/decide first (PyPI data); this is its answer when the server cannot be reached.",
    );
  return 0;
}
