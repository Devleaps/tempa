// The CLI's own telemetry: events are spooled locally (~/.tempa/spool/*.jsonl, cheap enough for every hook)
// and shipped later as OTLP/HTTP JSON logs to <otel_endpoint>/v1/logs with the telemetry token.
import { readdirSync, readFileSync, renameSync, rmSync, statSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { listEndpoints, loadCredentials } from "../credentials.js";
import { isRootOnly, loginForRemote, remoteKey } from "../tenants.js";
import { HttpError, requestJson } from "../http.js";
import type { SpoolRecord } from "../hook/state.js";
import { spool, spoolDir } from "../hook/state.js";
import { VERSION } from "../version.js";
import { telemetryToken } from "./token.js";

export type AttributeValue = string | number | boolean | string[];

export interface EventOptions {
  sessionId?: string;
  /** Normalised remote the event belongs to; picks the telemetry token (and so the node) at ingest. */
  repo?: string | null;
}

/** Spool one Tempa event. Never throws: telemetry must not break a hook. */
export function emit(
  ctx: Context,
  event: string,
  attributes: Record<string, AttributeValue>,
  options: EventOptions = {},
) {
  try {
    spool(ctx, {
      event,
      ...(options.sessionId ? { session_id: options.sessionId } : {}),
      repo: options.repo ?? null,
      attributes,
    });
  } catch {
    // best effort
  }
}

// --- OTLP JSON ------------------------------------------------------------------------------------------

type AnyValue =
  | { stringValue: string }
  | { intValue: string }
  | { doubleValue: number }
  | { boolValue: boolean }
  | { arrayValue: { values: AnyValue[] } };

function anyValue(value: unknown): AnyValue {
  if (typeof value === "boolean") return { boolValue: value };
  if (typeof value === "number")
    return Number.isInteger(value) ? { intValue: String(value) } : { doubleValue: value };
  if (Array.isArray(value)) return { arrayValue: { values: value.map(anyValue) } };
  return { stringValue: String(value) };
}

function kv(key: string, value: unknown) {
  return { key, value: anyValue(value) };
}

function nanos(iso: string): string {
  const ms = Date.parse(iso);
  return `${Number.isFinite(ms) ? ms : Date.now()}000000`;
}

/** An OTLP ExportLogsServiceRequest (JSON encoding) for spooled records. Pure. */
export function otlpLogs(records: SpoolRecord[], resource: { deviceId?: string; os: string; now: number }) {
  return {
    resourceLogs: [
      {
        resource: {
          attributes: [
            kv("service.name", "tempa-cli"),
            kv("service.version", VERSION),
            kv("os.type", resource.os),
            ...(resource.deviceId ? [kv("tempa.device", resource.deviceId)] : []),
          ],
        },
        scopeLogs: [
          {
            scope: { name: "tempa-cli", version: VERSION },
            logRecords: records.map((r) => {
              const attributes = (r.attributes ?? {}) as Record<string, unknown>;
              return {
                timeUnixNano: nanos(r.at),
                observedTimeUnixNano: `${resource.now}000000`,
                severityNumber: 9,
                severityText: "INFO",
                body: { stringValue: r.event },
                attributes: [
                  kv("event.name", r.event),
                  ...(r.session_id ? [kv("session.id", r.session_id)] : []),
                  ...Object.entries(attributes)
                    .filter(([, v]) => v !== undefined && v !== null)
                    .map(([k, v]) => kv(k, v)),
                ],
              };
            }),
          },
        ],
      },
    ],
  };
}

// --- flushing ----------------------------------------------------------------------------------------------

const MAX_AGE_MS = 7 * 86_400_000;
const STALE_INFLIGHT_MS = 2 * 60_000;
const BATCH = 500;

function claimFiles(ctx: Context): string[] {
  const dir = spoolDir(ctx);
  let names: string[];
  try {
    names = readdirSync(dir);
  } catch {
    return [];
  }
  const claimed: string[] = [];
  for (const name of names.sort()) {
    const path = join(dir, name);
    const inflight = name.includes(".inflight-");
    if (inflight) {
      try {
        if (Date.now() - statSync(path).mtimeMs < STALE_INFLIGHT_MS) continue; // another process is on it
      } catch {
        continue;
      }
    } else if (!name.endsWith(".jsonl")) {
      continue;
    }
    // Renaming is atomic: two flushing processes never send the same file.
    const target = join(dir, `${name.replace(/\.inflight-.*$/, "")}.inflight-${process.pid}-${Date.now()}`);
    try {
      renameSync(path, target);
      claimed.push(target);
    } catch {
      // someone else took it
    }
  }
  return claimed;
}

function parse(path: string): SpoolRecord[] {
  const out: SpoolRecord[] = [];
  let text = "";
  try {
    text = readFileSync(path, "utf8");
  } catch {
    return out;
  }
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    try {
      out.push(JSON.parse(line) as SpoolRecord);
    } catch {
      // torn line
    }
  }
  return out;
}

export interface FlushResult {
  sent: number;
  dropped: number;
  kept: number;
}

/**
 * Ship the spool. Records are grouped by repo (each group gets that repo's telemetry token). A group that
 * fails stays in the spool for the next flush; records older than a week are dropped. A 429 means the tenant
 * is over its ingest quota: the rest of that group is dropped, not kept, so a busy tenant never builds up a
 * backlog that keeps retrying into the same limit (docs/telemetry.md, "Ingest quota").
 */
export async function flush(ctx: Context, options: { timeoutMs?: number } = {}): Promise<FlushResult> {
  const result: FlushResult = { sent: 0, dropped: 0, kept: 0 };
  // Any login will do to start with (another endpoint's too, TEMPA-113): each group uses its repo's below.
  const creds =
    loadCredentials(ctx) ??
    listEndpoints(ctx)
      .map((e) => loadCredentials(ctx, undefined, e))
      .find(Boolean);
  if (!creds) return result;
  const files = claimFiles(ctx);
  if (!files.length) return result;
  const fresh: SpoolRecord[] = [];
  for (const file of files) {
    for (const r of parse(file)) {
      if (ctx.now() - Date.parse(r.at) > MAX_AGE_MS) result.dropped += 1;
      else fresh.push(r);
    }
  }
  const groups = new Map<string, SpoolRecord[]>();
  for (const r of fresh) {
    const key = typeof r.repo === "string" ? r.repo : "";
    groups.set(key, [...(groups.get(key) ?? []), r]);
  }
  const unsent: SpoolRecord[] = [];
  for (const [repo, records] of groups) {
    // A repo under strict mode's root rule (TEMPA-290): the tenant may not own it, so its events go nowhere.
    if (isRootOnly(ctx, remoteKey(repo || null))) {
      result.dropped += records.length;
      continue;
    }
    let sentInGroup = 0;
    try {
      const token = await telemetryToken(ctx, repo || null, { timeoutMs: options.timeoutMs ?? 3000 });
      // The device of the repo's login (TEMPA-066, TEMPA-113); the token's own claims win at ingest anyway.
      const login = loginForRemote(ctx, repo || null);
      const device = ((login && loadCredentials(ctx, login.tenant, login.endpoint)) || creds).device_id;
      if (!token.telemetry?.enabled) {
        result.dropped += records.length; // the profile turned telemetry off
        continue;
      }
      for (let i = 0; i < records.length; i += BATCH) {
        const batch = records.slice(i, i + BATCH);
        await requestJson(ctx.fetch, `${token.otel_endpoint.replace(/\/+$/, "")}/v1/logs`, {
          method: "POST",
          headers: { ...token.headers, "content-type": "application/json" },
          body: JSON.stringify(otlpLogs(batch, { deviceId: device, os: ctx.platform, now: ctx.now() })),
          timeoutMs: options.timeoutMs ?? 3000,
        });
        result.sent += batch.length;
        sentInGroup += batch.length;
      }
    } catch (err) {
      if (err instanceof HttpError && err.status === 429) result.dropped += records.length - sentInGroup;
      else unsent.push(...records.slice(sentInGroup));
    }
  }
  for (const file of files) rmSync(file, { force: true });
  // Kept as they were: a record spooled outside a hook must not take the flushing hook's harness.
  const untagged: Context = { ...ctx, harness: undefined };
  for (const r of unsent) {
    spool(untagged, r);
    result.kept += 1;
  }
  return result;
}
