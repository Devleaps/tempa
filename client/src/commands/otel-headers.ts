// `tempa otel-headers [--harness copilot]`: the OTLP auth headers as a JSON object of strings. Claude Code runs it
// as its otelHeadersHelper; GitHub Copilot as its `telemetry.headersProvider` (TEMPA-165), from the home
// directory and without the developer's environment, so the repo comes from what the `copilot` wrapper recorded for
// this Copilot process (TEMPA-199), else TEMPA_REPO_DIR, which the wrapper exports too.
import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import { repoContext } from "../sync.js";
import { REPO_DIR_VARIABLE } from "../telemetry/copilot-env.js";
import { copilotSessionDir } from "../telemetry/copilot-session.js";
import { telemetryToken } from "../telemetry/token.js";

export async function otelHeaders(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["harness"]);
  const harness = stringOption(args, "harness") ?? "claude-code";
  if (harness !== "claude-code" && harness !== "copilot")
    throw new UsageError(`tempa otel-headers serves claude-code and copilot, not ${harness}`);
  const dir =
    harness === "copilot"
      ? (ctx.env[REPO_DIR_VARIABLE] ?? copilotSessionDir(ctx) ?? ctx.cwd)
      : (ctx.env.CLAUDE_PROJECT_DIR ?? ctx.cwd);
  const token = await telemetryToken(ctx, repoContext(dir).remote, { harness });
  ctx.io.stdout(JSON.stringify(token.headers));
  return 0;
}
