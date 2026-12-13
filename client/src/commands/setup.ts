// tempa setup [--yes] [--harness ID] (TEMPA-138): detect the coding harnesses on this machine, show what Tempa
// supports in each, and install the right plugin per supported harness. Without --yes it only prints the commands.
// For Antigravity it also adds Tempa's user-level hook group where the App or the IDE is installed (TEMPA-184).
import {
  antigravitySetupLines,
  antigravityUserHooksState,
  detectAntigravitySurfaces,
  needsUserHooks,
  writeAntigravityUserHooks,
} from "../antigravity-surfaces.js";
import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import type { ExecFn } from "../doctor.js";
import { defaultExec } from "../doctor.js";
import { harnessIds } from "../harness/registry.js";
import type { DetectedHarness } from "../setup.js";
import { detectHarnesses, pendingInstalls, setupReport, shellLine } from "../setup.js";
import { loginStatus } from "./status.js";

/** Antigravity's surfaces, and with --yes its user-level hook group, once its plugin step is done. */
function antigravityStep(ctx: Context, h: DetectedHarness | undefined, write: boolean): string[] {
  if (!h?.found || h.descriptor.support !== "supported") return [];
  const surfaces = detectAntigravitySurfaces(ctx);
  const writes = write && needsUserHooks(surfaces);
  const state = writes ? writeAntigravityUserHooks(ctx) : antigravityUserHooksState(ctx);
  const lines = antigravitySetupLines(surfaces, state);
  if (writes && (state === "missing" || state === "stale"))
    return [
      ...lines.slice(0, -1),
      "  User-level hooks: Tempa's group written to ~/.gemini/config/hooks.json",
    ];
  return lines;
}

export function setupCommand(deps: { exec?: ExecFn } = {}) {
  return async (ctx: Context, args: ParsedArgs): Promise<number> => {
    rejectUnknown(args, ["yes", "harness"]);
    const only = stringOption(args, "harness");
    if (only !== undefined && !harnessIds().some((id) => id === only))
      throw new UsageError(`Unknown harness: ${only} (known: ${harnessIds().join(", ")})`);
    const exec = deps.exec ?? defaultExec;
    const out = (line: string) => ctx.io.stdout(line);
    const detected = (await detectHarnesses(ctx, exec)).filter((h) => !only || h.descriptor.id === only);
    for (const line of setupReport(detected)) out(line);
    if (!detected.some((h) => h.found)) {
      out("");
      out(
        "No coding harness found. Install Claude Code, GitHub Copilot or Codex, then run tempa setup again.",
      );
    }

    const pending = pendingInstalls(detected);
    let failed = false;
    if (pending.length && args.options.yes !== true) {
      out("");
      out("Run tempa setup --yes to run the install commands above.");
    } else if (pending.length) {
      out("");
      for (const h of pending) {
        let ok = true;
        for (const argv of h.install) {
          out(`$ ${shellLine(argv)}`);
          const [command = "", ...rest] = argv;
          const r = await exec(command, rest, { timeoutMs: 120_000 });
          if (r.code !== 0) {
            ctx.io.stderr(`tempa: ${shellLine(argv)} failed: ${(r.stderr || r.stdout).trim()}`);
            failed = true;
            ok = false;
            break;
          }
        }
        if (ok && h.next) out(`${h.descriptor.name}: ${h.next}`);
      }
    }

    const yes = args.options.yes === true;
    const antigravity = antigravityStep(
      ctx,
      detected.find((h) => h.descriptor.id === "antigravity"),
      yes,
    );
    if (antigravity.length) {
      out("");
      out("Antigravity:");
      for (const line of antigravity) out(line);
      if (!yes && /: to (add|update)/.test(antigravity.at(-1) ?? ""))
        out("  Run tempa setup --yes to write it; your own hooks in that file stay.");
    }

    // One login per endpoint and tenant (~/.tempa) serves every harness.
    const login = await loginStatus(ctx, true);
    out("");
    out(
      login.state === "logged-in"
        ? `Login: ${login.user} on ${login.endpoint}; every harness uses this login.`
        : "Login: not logged in. Run tempa login once; every harness uses that login.",
    );
    return failed ? 1 : 0;
  };
}

export const setup = setupCommand();
