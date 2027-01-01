// What `tempa doctor` says about the session trails: what waits for the server, and what was given up.
import type { Context } from "../context.js";
import type { CheckResult } from "../doctor.js";
import { queuedJobs } from "./capture.js";
import { queuedReports } from "./reports.js";
import { dropped, retries, waiting } from "./store.js";

const DAY_MS = 86_400_000;

/** Undefined when nothing was ever captured on this machine, or when all of it was delivered. */
export function trailCheck(ctx: Context, on: boolean): CheckResult | undefined {
  const queue = waiting(ctx);
  const parts = queue.parts + queuedJobs(ctx).length + queuedReports(ctx).length;
  const lost = dropped(ctx);
  if (!parts && !lost.length) {
    return on
      ? { name: "Decision trail", status: "pass", detail: "on; nothing waits to be uploaded" }
      : undefined;
  }
  const said: string[] = [];
  if (parts) {
    const days = queue.oldest === undefined ? 0 : Math.floor((ctx.now() - queue.oldest) / DAY_MS);
    const age = days > 0 ? `, the oldest for ${days} day(s)` : "";
    said.push(`${parts} part(s) (${size(queue.bytes)}) wait to be uploaded${age}`);
    const errors = [...new Set(Object.values(retries(ctx)).map((retry) => retry.error))];
    if (errors.length) said.push(`the last upload failed: ${errors.join("; ")}`);
  }
  if (lost.length) {
    const reasons = [...new Set(lost.map((one) => one.reason))].join(", ");
    said.push(
      `${lost.length} part(s) were dropped in the last 30 days (${reasons}): those trails have a gap`,
    );
  }
  const old = queue.oldest !== undefined && ctx.now() - queue.oldest > DAY_MS;
  if (!lost.length && !old) return { name: "Decision trail", status: "pass", detail: said.join("; ") };
  return {
    name: "Decision trail",
    status: "warn",
    detail: said.join("; "),
    ...(parts
      ? { fix: "tempa trail upload (check the login and the endpoint above when it keeps failing)" }
      : {}),
  };
}

function size(bytes: number): string {
  return bytes < 1024 * 1024 ? `${Math.ceil(bytes / 1024)} KiB` : `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
}
