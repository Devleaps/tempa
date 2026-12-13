import { describe, expect, it, vi } from "vitest";
import { LogBudget, MAX_REPORT_BYTES, handleCspReport } from "./csp-report";

function report(body: unknown, type = "application/csp-report"): Request {
  return new Request("http://localhost/api/csp-report", {
    method: "POST",
    headers: { "content-type": type },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}

const VIOLATION = {
  "csp-report": {
    "document-uri": "http://localhost/tree?node=acme",
    "effective-directive": "script-src-elem",
    "blocked-uri": "https://cdn.example.net/lib.js",
  },
};

describe("POST /api/csp-report (TEMPA-175)", () => {
  it("logs one short line per violation and answers 204", async () => {
    const log = vi.fn();
    const answer = await handleCspReport(report(VIOLATION), new LogBudget(30), log);
    expect(answer.status).toBe(204);
    expect(log).toHaveBeenCalledTimes(1);
    expect(log).toHaveBeenCalledWith(
      "csp violation: script-src-elem blocked https://cdn.example.net on /tree",
    );
  });

  it("refuses a body that is too large before reading it as JSON", async () => {
    const log = vi.fn();
    const answer = await handleCspReport(report("x".repeat(MAX_REPORT_BYTES + 1)), new LogBudget(30), log);
    expect(answer.status).toBe(413);
    expect(log).not.toHaveBeenCalled();
  });

  it("ignores what is not a report", async () => {
    const log = vi.fn();
    const budget = new LogBudget(30);
    expect((await handleCspReport(report("{not json"), budget, log)).status).toBe(204);
    expect((await handleCspReport(report({ hello: "world" }, "application/json"), budget, log)).status).toBe(
      204,
    );
    expect(log).not.toHaveBeenCalled();
  });

  it("logs at most a budget of lines a minute, so reports cannot flood the logs", async () => {
    const log = vi.fn();
    let now = 0;
    const budget = new LogBudget(30, () => now);
    for (let i = 0; i < 100; i++) await handleCspReport(report(VIOLATION), budget, log);
    expect(log).toHaveBeenCalledTimes(30);
    now += 60_000;
    await handleCspReport(report(VIOLATION), budget, log);
    expect(log).toHaveBeenCalledTimes(31);
  });
});
