import type { ParsedArgs } from "../args.js";
import { rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import type { DoctorDeps } from "../doctor.js";
import { defaultExec, formatResults, runChecks } from "../doctor.js";
import { rememberRuntime } from "../runtime.js";

export function doctorCommand(deps: Partial<DoctorDeps> = {}) {
  return async (ctx: Context, args: ParsedArgs): Promise<number> => {
    rejectUnknown(args, ["repo"]);
    // The node and tempa running now work, so tell the plugin's launcher about them first.
    rememberRuntime(ctx);
    const repoDir = stringOption(args, "repo");
    const results = await runChecks(ctx, { exec: deps.exec ?? defaultExec, ...(repoDir ? { repoDir } : {}) });
    for (const line of formatResults(results)) ctx.io.stdout(line);
    return results.some((r) => r.status === "fail") ? 1 : 0;
  };
}

export const doctor = doctorCommand();
