/** The config source's syncs (TEMPA-081): pure helpers for the Config page's source card and its tests. */
import type { ConfigSyncRun, SyncOutcome } from "./api-types";

export const OUTCOME_LABELS: Record<SyncOutcome, string> = {
  queued: "queued",
  ingested: "new version",
  up_to_date: "up to date",
  skipped: "skipped",
  ignored: "ignored",
  error: "failed",
};

export function outcomeTone(outcome: SyncOutcome): "ok" | "warn" | "err" | "neutral" {
  if (outcome === "error") return "err";
  if (outcome === "ingested") return "ok";
  if (outcome === "queued") return "warn";
  return "neutral";
}

const SENDERS: Record<string, string> = {
  github: "GitHub",
  gitlab: "GitLab",
  bitbucket: "Bitbucket",
  azure: "Azure DevOps",
  git: "a Git host",
};

/** Who started a sync, in a few words. */
export function triggerText(run: Pick<ConfigSyncRun, "trigger" | "sender" | "actor">): string {
  if (run.trigger === "webhook") return `webhook from ${SENDERS[run.sender ?? "git"] ?? run.sender}`;
  if (run.trigger === "manual") return `sync now by ${run.actor ?? "someone"}`;
  return "catch-up";
}

/** What came of a sync: the version and its status, why it was ignored, or the error. */
export function resultText(
  run: Pick<ConfigSyncRun, "outcome" | "version" | "status" | "error" | "ref">,
): string {
  if (run.outcome === "error") return run.error ?? "failed";
  if (run.outcome === "ignored")
    return run.ref ? `a push to ${run.ref}, not the source's branch` : "not a push";
  if (run.outcome === "ingested")
    return `${(run.version ?? "").slice(0, 12)}${run.status ? ` (${run.status})` : ""}`;
  if (run.outcome === "queued") return "running";
  return "";
}

/** Whether the history still has a run in progress, so the page polls until it settles. */
export function hasQueued(runs: Pick<ConfigSyncRun, "outcome">[]): boolean {
  return runs.some((r) => r.outcome === "queued");
}

export const HOST_LABELS: Record<string, string> = {
  github: "GitHub",
  gitlab: "GitLab",
  bitbucket: "Bitbucket",
  azure: "Azure DevOps",
};
