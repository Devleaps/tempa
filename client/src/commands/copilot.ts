// `tempa copilot cloud-agent enable` (TEMPA-163): a pull request that opts a repo in to Tempa's guardrails in the
// GitHub Copilot cloud agent. See client/src/cloud-agent/ and docs/harnesses.md.
import { resolve } from "node:path";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { BundleError } from "../cloud-agent/bundle.js";
import type { PullRequestOpener } from "../cloud-agent/enable.js";
import { CloudAgentError, enableCloudAgent } from "../cloud-agent/enable.js";
import type { Context } from "../context.js";

const USAGE =
  "tempa copilot cloud-agent enable [--repo PATH] [--base BRANCH] [--branch NAME] [--cli PATH] [--no-push]";

export function copilotCommand(openPullRequest?: PullRequestOpener) {
  return async (ctx: Context, args: ParsedArgs): Promise<number> => {
    rejectUnknown(args, ["repo", "base", "branch", "cli", "no-push"]);
    const [area, action, ...rest] = args.positionals;
    if (area !== "cloud-agent" || action !== "enable" || rest.length) throw new UsageError(USAGE);
    const base = stringOption(args, "base");
    const branch = stringOption(args, "branch");
    // The CLI that runs now is the one committed, unless --cli names another (a plugin's bin/tempa.mjs)
    const cliPath = stringOption(args, "cli") ?? process.argv[1] ?? "";
    const push = args.options["no-push"] !== true;
    try {
      const result = await enableCloudAgent(
        ctx,
        {
          repoDir: resolve(stringOption(args, "repo") ?? ctx.cwd),
          cliPath: resolve(cliPath),
          push,
          ...(base ? { base } : {}),
          ...(branch ? { branch } : {}),
        },
        ...(openPullRequest ? [openPullRequest] : []),
      );
      const b = result.bundle;
      ctx.io.stdout(
        `Branch ${result.branch} (${result.commit.slice(0, 12)}) on ${result.base}: ${result.files.join(", ")}`,
      );
      ctx.io.stdout(
        `Policies: ${b.policies.bundles.join(", ")} from ${b.tenant.name} config ${b.profile_version}, module ${b.policies.wasm.sha256.slice(0, 12)}`,
      );
      if (!result.pushed) {
        ctx.io.stdout(`Not pushed (--no-push). Review it with: git show ${result.branch}`);
      } else if (result.pullRequest) {
        ctx.io.stdout(`Pull request: ${result.pullRequest}`);
      } else {
        ctx.io.stdout(`Pushed. Open the pull request: ${result.compareUrl}`);
      }
      ctx.io.stdout(
        "Nothing is active until a person merges it. The cloud agent's firewall needs no Tempa host allowlisted.",
      );
      return 0;
    } catch (err) {
      if (!(err instanceof CloudAgentError || err instanceof BundleError)) throw err;
      ctx.io.stderr(`tempa: ${err.message}`);
      return 1;
    }
  };
}

export const copilot = copilotCommand();
