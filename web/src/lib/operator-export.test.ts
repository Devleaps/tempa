import { describe, expect, it } from "vitest";
import { exportResponseHeaders } from "./operator-export";

const upstream = (disposition: string | null) => ({
  headers: new Headers(disposition ? { "content-disposition": disposition } : {}),
});

describe("exportResponseHeaders", () => {
  it("keeps tempa-api's file name and never caches", () => {
    expect(
      exportResponseHeaders(upstream('attachment; filename="tempa-export-acme-20261101.json"'), "acme"),
    ).toEqual({
      "content-type": "application/json",
      "content-disposition": 'attachment; filename="tempa-export-acme-20261101.json"',
      "cache-control": "no-store",
    });
  });

  it("falls back to a safe name of its own", () => {
    expect(exportResponseHeaders(upstream(null), "acme")["content-disposition"]).toBe(
      'attachment; filename="tempa-export-acme.json"',
    );
    expect(
      exportResponseHeaders(upstream('attachment; filename="../../etc"; x'), 'a"b')["content-disposition"],
    ).toBe('attachment; filename="tempa-export-ab.json"');
  });
});
