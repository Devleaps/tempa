// Checking an audit log export offline (TEMPA-133, docs/audit.md "Verifying an export"), the same check as
// tempa-api's `tempa_api/audit/export.py`: both are tested on client/test/fixtures/audit-export.jsonl.
import { createHash } from "node:crypto";

export const GENESIS = "0".repeat(64);
/** What a row's hash covers, after its `prev_hash`. */
export const CHAINED_FIELDS = [
  "tenant_id",
  "at",
  "actor",
  "action",
  "target",
  "node_path",
  "channel",
  "details",
] as const;
export const FIELDS = ["id", ...CHAINED_FIELDS, "prev_hash", "hash"] as const;
const NULLABLE = new Set(["target", "node_path"]);

export type ExportRow = Record<string, unknown>;

export class ExportFormatError extends Error {}

/** Code point order, as Python sorts `str` keys (JavaScript's default sort compares UTF-16 units). */
function byCodePoint(a: string, b: string): number {
  const x = Array.from(a);
  const y = Array.from(b);
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const d = (x[i]!.codePointAt(0) ?? 0) - (y[i]!.codePointAt(0) ?? 0);
    if (d !== 0) return d;
  }
  return x.length - y.length;
}

/**
 * Python's `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`. Strings, integers,
 * booleans and null serialise the same in both languages; Tempa writes no fractional numbers in the audit log.
 */
export function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value) ?? "null";
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  const entries = Object.keys(value as Record<string, unknown>)
    .sort(byCodePoint)
    .map((k) => `${JSON.stringify(k)}:${canonicalJson((value as Record<string, unknown>)[k])}`);
  return `{${entries.join(",")}}`;
}

export function rowHash(row: ExportRow): string {
  const fields: Record<string, unknown> = {};
  for (const f of CHAINED_FIELDS) fields[f] = row[f] ?? null;
  return createHash("sha256")
    .update(String(row.prev_hash) + canonicalJson(fields), "utf8")
    .digest("hex");
}

/** RFC 4180 records (quoted fields may hold commas, quotes and newlines). */
function csvRecords(text: string): string[][] {
  const records: string[][] = [];
  let record: string[] = [];
  let cell = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i]!;
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') {
        cell += '"';
        i++;
      } else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") {
      record.push(cell);
      cell = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      record.push(cell);
      records.push(record);
      record = [];
      cell = "";
    } else cell += c;
  }
  if (cell !== "" || record.length) {
    record.push(cell);
    records.push(record);
  }
  return records;
}

function csvRow(header: string[], cells: string[], line: number): ExportRow {
  const row: ExportRow = {};
  header.forEach((name, i) => (row[name] = cells[i] ?? ""));
  const id = Number(row.id);
  if (!Number.isInteger(id)) throw new ExportFormatError(`line ${line}: id is not a number`);
  row.id = id;
  try {
    row.details = JSON.parse(String(row.details));
  } catch {
    throw new ExportFormatError(`line ${line}: details is not JSON`);
  }
  for (const name of NULLABLE) if (row[name] === "") row[name] = null;
  return row;
}

/** The rows of a JSONL or CSV export, told apart by the first character. */
export function parseExport(text: string): ExportRow[] {
  if (text.trimStart().startsWith("{")) {
    return text.split("\n").flatMap((line, i) => {
      if (!line.trim()) return [];
      let value: unknown;
      try {
        value = JSON.parse(line);
      } catch {
        throw new ExportFormatError(`line ${i + 1} is not JSON`);
      }
      if (value === null || typeof value !== "object" || Array.isArray(value))
        throw new ExportFormatError(`line ${i + 1} is not a JSON object`);
      return [value as ExportRow];
    });
  }
  const [header, ...records] = csvRecords(text);
  if (!header || header.join(",") !== FIELDS.join(","))
    throw new ExportFormatError(`the CSV header is not ${FIELDS.join(",")}`);
  return records.map((cells, i) => csvRow(header, cells, i + 2));
}

export interface Check {
  ok: boolean;
  rows: number;
  /** Consecutive rows whose `prev_hash` is the previous row's `hash`. */
  links: number;
  /** Rows that do not link to the row before them (a filtered export, or a missing row). */
  gaps: number[];
  /** The first row starts the tenant's chain. */
  fromGenesis: boolean;
  brokenAt?: number;
  reason?: string;
}

function fail(check: Check, row: ExportRow | undefined, reason: string): Check {
  const id = row?.id;
  return { ...check, ok: false, reason, ...(typeof id === "number" ? { brokenAt: id } : {}) };
}

/**
 * Each row's hash and the links between rows; `strict`: a complete chain from the genesis; `head`: the last
 * row is that hash (the export's `X-Tempa-Chain-Head`), so nothing after it was left out.
 */
export function checkExport(rows: ExportRow[], options: { strict?: boolean; head?: string } = {}): Check {
  let check: Check = { ok: true, rows: 0, links: 0, gaps: [], fromGenesis: false };
  let tenant: unknown;
  let previous: ExportRow | undefined;
  for (const row of rows) {
    const missing = FIELDS.filter((f) => !(f in row));
    if (missing.length) return fail(check, row, `a row without ${missing.join(", ")}`);
    if (previous === undefined) tenant = row.tenant_id;
    else if (row.tenant_id !== tenant) return fail(check, row, "rows of more than one tenant");
    if (rowHash(row) !== row.hash) return fail(check, row, "row content does not match its hash");
    if (previous === undefined) check.fromGenesis = row.prev_hash === GENESIS;
    else if (row.prev_hash === previous.hash) check.links++;
    else if (Number(row.id) <= Number(previous.id)) return fail(check, row, "rows are out of order");
    else check.gaps.push(Number(row.id));
    previous = row;
    check = { ...check, rows: check.rows + 1 };
  }
  if (options.strict && !check.fromGenesis)
    return fail(check, rows[0], "the export does not start at the genesis");
  if (options.strict && check.gaps.length)
    return fail(check, { id: check.gaps[0] }, "prev_hash does not match the previous row");
  if (options.head !== undefined && previous?.hash !== options.head)
    return fail(check, previous, "the last row is not the chain head");
  return check;
}
