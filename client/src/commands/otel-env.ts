// `tempa otel-env --harness copilot|codex|gemini-cli`: the harness's OpenTelemetry settings for the repo in the current
// directory, as shell lines the rendered `copilot` (TEMPA-165), `codex` (TEMPA-147) or `gemini` (TEMPA-156) wrapper evaluates. Prints
// nothing when the profile turns telemetry off or no token can be had, so the harness then starts without exporting.
import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import { repoContext } from "../sync.js";
import { codexOtelLines } from "../telemetry/codex-env.js";
import { copilotOtelEnv, shellExports } from "../telemetry/copilot-env.js";
import { recordCopilotSession } from "../telemetry/copilot-session.js";
import { geminiOtelEnv } from "../telemetry/gemini-env.js";
import { telemetryToken } from "../telemetry/token.js";

/**
 * The token in the environment is the fallback for a Copilot without the rendered headers provider, and stays
 * for the whole session, so it is fetched fresh unless the cached one still has 55 minutes left.
 */
export const COPILOT_TOKEN_FRESH_FOR_MS = 55 * 60_000;

const NAMES = { copilot: "Copilot", codex: "Codex", "gemini-cli": "Gemini CLI" } as const;

/**
 * The process that becomes Copilot: `--pid` from the wrapper, its own subshell, which runs `exec copilot`. Only the
 * wrapper passes it, so running `tempa otel-env` by hand records nothing.
 */
function copilotPid(args: ParsedArgs): number | undefined {
  const given = stringOption(args, "pid");
  if (given === undefined) return undefined;
  if (!/^[1-9][0-9]*$/.test(given)) throw new UsageError("--pid takes a process id");
  return Number(given);
}

export async function otelEnv(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["harness", "pid"]);
  const harness = stringOption(args, "harness");
  if (harness !== "copilot" && harness !== "codex" && harness !== "gemini-cli")
    throw new UsageError("tempa otel-env needs --harness copilot, codex or gemini-cli");
  const repo = repoContext(ctx.cwd);
  // For Copilot's headers provider, which runs without the session's directory or environment (TEMPA-199).
  const pid = harness === "copilot" ? copilotPid(args) : undefined;
  if (pid) recordCopilotSession(ctx, pid, repo.git?.root ?? ctx.cwd);
  try {
    // Both keep the token in the environment for the whole session (Codex has no headers provider at all).
    const token = await telemetryToken(ctx, repo.remote, {
      harness,
      freshForMs: COPILOT_TOKEN_FRESH_FOR_MS,
      timeoutMs: 3000,
    });
    const lines =
      harness === "codex"
        ? codexOtelLines(token)
        : harness === "gemini-cli"
          ? shellExports(geminiOtelEnv(token))
          : shellExports(copilotOtelEnv(token, repo.git?.root ?? ctx.cwd));
    for (const line of lines) ctx.io.stdout(line);
  } catch (err) {
    ctx.io.stderr(`tempa: no telemetry for this ${NAMES[harness]} session (${(err as Error).message})`);
    // Gemini logs prompts by default: without a token it still must not (TEMPA-156).
    if (harness === "gemini-cli") ctx.io.stdout("export GEMINI_TELEMETRY_LOG_PROMPTS=false");
  }
  return 0;
}
