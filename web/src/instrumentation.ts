import { bootProblem } from "./lib/boot";

/**
 * Runs once when the server starts, before it answers anything (Next.js instrumentation hook). A production
 * server with a missing or short `TEMPA_WEB_SESSION_SECRET` exits here (TEMPA-236), so the pod never becomes
 * Ready instead of answering every request with a 500.
 */
export async function register(): Promise<void> {
  const problem = bootProblem();
  if (!problem) return;
  console.error(`tempa-web cannot start: ${problem}`);
  // The edge runtime has no process.exit; failing its registration is the most it can do.
  if (process.env.NEXT_RUNTIME !== "nodejs") throw new Error(problem);
  process.exit(1);
}
