import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { canonicalJson, checkExport, parseExport, rowHash } from "../src/audit/verify.js";
import type { ExportRow } from "../src/audit/verify.js";
import { run } from "../src/cli.js";
import { testContext } from "./helpers.js";

// Exported by tempa-api's own code (api/tests/test_audit_export.py checks the same file).
const FIXTURE = join(import.meta.dirname, "fixtures", "audit-export.jsonl");
const TEXT = readFileSync(FIXTURE, "utf8");
const HEAD = "837004e595a02edce9d0d8b907c4cdaea652f80a13eb14ea63788df85a627bb3";

function csvOf(rows: ExportRow[]): string {
  const header = "id,tenant_id,at,actor,action,target,node_path,channel,details,prev_hash,hash";
  const cell = (v: unknown) => {
    const s = v === null ? "" : typeof v === "object" ? canonicalJson(v) : String(v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const fields = header.split(",");
  return [header, ...rows.map((r) => fields.map((f) => cell(r[f])).join(","))].join("\n") + "\n";
}

describe("audit export verification", () => {
  it("recomputes tempa-api's hashes: the canonical form is the same in both languages", () => {
    const rows = parseExport(TEXT);
    expect(rows).toHaveLength(4);
    for (const row of rows) expect(rowHash(row)).toBe(row.hash);
    expect(checkExport(rows, { strict: true, head: HEAD })).toEqual({
      ok: true,
      rows: 4,
      links: 3,
      gaps: [],
      fromGenesis: true,
    });
  });

  it("writes canonical JSON like Python's sort_keys, compact and unescaped", () => {
    expect(canonicalJson({ b: 1, a: [true, null, 'é\n"✓'], c: {} })).toBe(
      '{"a":[true,null,"é\\n\\"✓"],"b":1,"c":{}}',
    );
  });

  it("finds an edited, removed or reordered row", () => {
    const rows = parseExport(TEXT);
    const edited = rows.map((r) => ({ ...r }));
    edited[2]!.actor = "mallory@example.com";
    expect(checkExport(edited)).toMatchObject({
      ok: false,
      brokenAt: 3,
      reason: "row content does not match its hash",
    });
    const removed = [rows[0]!, rows[2]!, rows[3]!];
    expect(checkExport(removed)).toMatchObject({ ok: true, gaps: [3] });
    expect(checkExport(removed, { strict: true })).toMatchObject({
      ok: false,
      reason: "prev_hash does not match the previous row",
    });
    expect(checkExport([rows[1]!, rows[0]!])).toMatchObject({ ok: false, reason: "rows are out of order" });
    expect(checkExport(rows.slice(0, 3), { head: HEAD })).toMatchObject({
      ok: false,
      reason: "the last row is not the chain head",
    });
    expect(checkExport(rows.slice(1), { strict: true })).toMatchObject({
      ok: false,
      reason: "the export does not start at the genesis",
    });
  });

  it("reads the CSV format, with null as an empty cell", () => {
    const rows = parseExport(TEXT);
    const fromCsv = parseExport(csvOf(rows));
    expect(fromCsv).toEqual(rows);
    expect(checkExport(fromCsv, { strict: true }).ok).toBe(true);
  });
});

describe("tempa audit verify", () => {
  it("says an intact export is intact, anchored at the chain head", async () => {
    const ctx = testContext();
    writeFileSync(join(ctx.cwd, "audit.jsonl"), TEXT);
    expect(await run(["audit", "verify", "audit.jsonl", "--strict", "--head", `4:${HEAD}`], ctx)).toBe(0);
    expect(ctx.out[0]).toBe(
      "audit export intact: 4 rows, 3 links, from the genesis, ending at the chain head",
    );
  });

  it("names the broken row and exits 1", async () => {
    const ctx = testContext();
    writeFileSync(join(ctx.cwd, "audit.jsonl"), TEXT.replace("lead@acme.example", "mallory@acme.example"));
    expect(await run(["audit", "verify", "audit.jsonl"], ctx)).toBe(1);
    expect(ctx.err[0]).toBe("audit export BROKEN at row 3: row content does not match its hash");
  });

  it("reports the gaps of a filtered export, which --strict refuses", async () => {
    const ctx = testContext();
    const lines = TEXT.trim().split("\n");
    writeFileSync(join(ctx.cwd, "some.jsonl"), `${lines[0]}\n${lines[2]}\n`);
    expect(await run(["audit", "verify", "some.jsonl"], ctx)).toBe(0);
    expect(ctx.out[0]).toContain("1 gap(s) between rows");
    expect(await run(["audit", "verify", "some.jsonl", "--strict"], ctx)).toBe(1);
  });

  it("refuses a file that is no export, a missing file and bad usage", async () => {
    const ctx = testContext();
    writeFileSync(join(ctx.cwd, "x.csv"), "a,b\n1,2\n");
    expect(await run(["audit", "verify", "x.csv"], ctx)).toBe(1);
    expect(ctx.err[0]).toContain("is not an audit export: the CSV header is not id,tenant_id");
    expect(await run(["audit", "verify", "missing.jsonl"], ctx)).toBe(1);
    expect(ctx.err[1]).toBe("tempa: cannot read missing.jsonl");
    expect(await run(["audit"], ctx)).toBe(2);
    expect(await run(["audit", "verify"], ctx)).toBe(2);
    expect(await run(["audit", "verify", "x.csv", "--bogus"], ctx)).toBe(2);
  });
});
