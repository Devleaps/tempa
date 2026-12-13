import { cspViolations } from "./csp";

/**
 * The browser's Content-Security-Policy violation reports (TEMPA-175), as one short log line each: in
 * report-only mode the pod logs show what enforcing would block (docs/web.md, "Content-Security-Policy").
 * Nobody is signed in on a report, so the body is capped and the lines a minute are limited.
 */

export const MAX_REPORT_BYTES = 16_384;

/** At most `perMinute` lines in each minute, per process. */
export class LogBudget {
  private windowStart = 0;
  private used = 0;

  constructor(
    private readonly perMinute: number,
    private readonly now: () => number = Date.now,
  ) {}

  take(): boolean {
    const now = this.now();
    if (now - this.windowStart >= 60_000) {
      this.windowStart = now;
      this.used = 0;
    }
    if (this.used >= this.perMinute) return false;
    this.used += 1;
    return true;
  }
}

function parse(body: string): unknown {
  try {
    return JSON.parse(body);
  } catch {
    return null;
  }
}

export async function handleCspReport(
  request: Request,
  budget: LogBudget,
  log: (line: string) => void = console.warn,
): Promise<Response> {
  if (Number(request.headers.get("content-length") ?? 0) > MAX_REPORT_BYTES) {
    return new Response(null, { status: 413 });
  }
  const body = await request.text();
  if (body.length > MAX_REPORT_BYTES) return new Response(null, { status: 413 });
  for (const v of cspViolations(parse(body))) {
    if (!budget.take()) break;
    log(`csp violation: ${v.directive} blocked ${v.blocked} on ${v.page}`);
  }
  return new Response(null, { status: 204 });
}
