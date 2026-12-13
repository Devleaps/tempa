// `tempa trail upload` (#678): uploads the queued decision trail segments. The hook starts it in the background
// when an agent creates a pull request or pushes to one; nobody needs to run it by hand.
import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown } from "../args.js";
import type { Context } from "../context.js";
import { uploadQueued } from "../trail/capture.js";

export async function trail(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, []);
  const [sub, ...rest] = args.positionals;
  if (sub !== "upload" || rest.length) throw new UsageError("tempa trail upload");
  await uploadQueued(ctx);
  return 0;
}
