import { sessionSecret } from "./cookie-signing";

/**
 * Why a production server must not start, or null (TEMPA-236). A server without a valid session secret would
 * pass its readiness probe and then fail every request, so it refuses to start instead. `next build` runs with
 * `NODE_ENV=production` and no secrets, so the build phase is left alone.
 */
export function bootProblem(env: NodeJS.ProcessEnv = process.env): string | null {
  if (env.NODE_ENV !== "production" || env.NEXT_PHASE === "phase-production-build") return null;
  try {
    sessionSecret(env);
  } catch (err) {
    return err instanceof Error ? err.message : String(err);
  }
  return null;
}
