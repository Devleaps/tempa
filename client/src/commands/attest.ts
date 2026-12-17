import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown } from "../args.js";
import { clearAttestation, lastAccount, readAttestation, writeAttestation } from "../account/detect.js";
import { ACCOUNTS_GUIDE, PRIVACY_CONTROLS } from "../account/policy.js";
import type { Context } from "../context.js";

/**
 * `tempa attest --no-training`: record on this device that model training is off for the developer's Claude
 * account (TEMPA-132). Tempa cannot see that setting, so this is the developer's statement; the heartbeat
 * sends its date and CLI version, nothing else. `--withdraw` takes it back; no option shows the state.
 */
export async function attest(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["no-training", "withdraw"]);
  if (args.positionals.length) throw new UsageError(`Unexpected argument: ${args.positionals[0]}`);
  if (args.options["no-training"] && args.options.withdraw)
    throw new UsageError("Use --no-training or --withdraw, not both");
  if (args.options["no-training"]) {
    const recorded = writeAttestation(ctx);
    ctx.io.stdout(
      `Recorded: model training is off for your Claude account (${recorded.attested_at}). ` +
        "Tempa sends this with the next heartbeat. If you turn training on again, run 'tempa attest --withdraw'.",
    );
    return 0;
  }
  if (args.options.withdraw) {
    ctx.io.stdout(clearAttestation(ctx) ? "Attestation withdrawn." : "There was no attestation to withdraw.");
    return 0;
  }
  const seen = lastAccount(ctx);
  const attestation = readAttestation(ctx);
  ctx.io.stdout(
    [
      `Last Claude Code session: ${seen ? `${seen.kind} (${seen.signal}, ${seen.at})` : "none seen yet"}`,
      `Training attestation: ${attestation ? `model training off, recorded ${attestation.attested_at}` : "none"}`,
      "",
      "A personal Claude account (Pro, Max) falls under Anthropic's consumer terms: with model training on,",
      "Anthropic may train on your sessions and keep them for five years. Team and Enterprise seats, API keys",
      "and cloud providers are not used for training.",
      `Turn training off at ${PRIVACY_CONTROLS}, then run 'tempa attest --no-training'.`,
      `More: ${ACCOUNTS_GUIDE}`,
    ].join("\n"),
  );
  return 0;
}
