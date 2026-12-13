import { LogBudget, handleCspReport } from "@/lib/csp-report";

/** Content-Security-Policy violation reports from browsers (TEMPA-175): one log line each, 30 a minute at most. */
const budget = new LogBudget(30);

export async function POST(request: Request): Promise<Response> {
  return handleCspReport(request, budget);
}
