// `tempa trail upload` (#678): reads what sessions added to their transcripts and uploads what waits. The hooks start
// it in the background after every turn; nobody needs to run it by hand.
import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown } from "../args.js";
import type { Context } from "../context.js";
import { work } from "../trail/worker.js";

export async function trail(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, []);
  const [sub, ...rest] = args.positionals;
  if (sub !== "upload" || rest.length) throw new UsageError("tempa trail upload");
  await work(ctx);
  return 0;
}
