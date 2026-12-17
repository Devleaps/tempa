import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { ExportFormatError, checkExport, parseExport } from "../audit/verify.js";
import type { ExportRow } from "../audit/verify.js";
import type { Context } from "../context.js";

/**
 * `tempa audit verify FILE [--strict] [--head HASH]` (TEMPA-133): check an audit log export (JSONL or CSV)
 * offline, without Tempa: every row's hash, the links between consecutive rows, and with `--strict` a
 * complete chain from the genesis; `--head` is the export's `X-Tempa-Chain-Head` (`id:hash` or the hash).
 * Exit 0 intact, 1 broken or not an export, 2 usage.
 */
export async function audit(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["strict", "head"]);
  const [sub, file, ...extra] = args.positionals;
  if (sub !== "verify") throw new UsageError("Usage: tempa audit verify FILE [--strict] [--head HASH]");
  if (!file || extra.length) throw new UsageError("tempa audit verify takes one export file");
  const head = stringOption(args, "head")?.split(":").pop();
  let text: string;
  try {
    text = readFileSync(resolve(ctx.cwd, file), "utf8");
  } catch {
    ctx.io.stderr(`tempa: cannot read ${file}`);
    return 1;
  }
  let rows: ExportRow[];
  try {
    rows = parseExport(text);
  } catch (err) {
    if (!(err instanceof ExportFormatError)) throw err;
    ctx.io.stderr(`tempa: ${file} is not an audit export: ${err.message}`);
    return 1;
  }
  const result = checkExport(rows, { strict: args.options.strict === true, ...(head ? { head } : {}) });
  if (!result.ok) {
    const at = result.brokenAt === undefined ? "" : ` at row ${result.brokenAt}`;
    ctx.io.stderr(`audit export BROKEN${at}: ${result.reason}`);
    return 1;
  }
  const start = result.fromGenesis ? "from the genesis" : "not from the genesis";
  const gaps = result.gaps.length
    ? `, ${result.gaps.length} gap(s) between rows (a filtered export, or rows missing: --strict refuses them)`
    : "";
  const anchored = head ? ", ending at the chain head" : "";
  ctx.io.stdout(
    `audit export intact: ${result.rows} rows, ${result.links} links, ${start}${gaps}${anchored}`,
  );
  return 0;
}
