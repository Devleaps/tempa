// The Gemini CLI's OpenTelemetry settings (TEMPA-156), from its telemetry docs and source (`telemetry/sdk.ts`,
// `telemetry/config.ts`, read 2026-11-04). Each `telemetry.*` setting has a `GEMINI_TELEMETRY_*` variable that wins
// over the settings files; with `target: local` and an OTLP endpoint over `http`, Gemini exports to
// `<endpoint>/v1/logs`, `/v1/metrics` and `/v1/traces` with the headers from GEMINI_TELEMETRY_OTLP_HEADERS (JSON or
// `key=value`). The token expires, so it is never written to a settings file: the rendered `gemini` wrapper
// (render/gemini.ts) asks `tempa otel-env --harness gemini-cli` for these at every start. Pure.
import type { TelemetryToken } from "./token.js";

/**
 * What a Gemini session exports to Tempa with, from the repo's token. Prompts only where the profile opts in:
 * Gemini's own default for `logPrompts` is true, so Tempa always says it. With telemetry off nothing is exported,
 * but prompt logging is still set off.
 */
export function geminiOtelEnv(
  token: Pick<TelemetryToken, "otel_endpoint" | "headers" | "telemetry">,
): Record<string, string> {
  const prompts = token.telemetry.enabled && token.telemetry.log_prompts ? "true" : "false";
  if (!token.telemetry.enabled) return { GEMINI_TELEMETRY_LOG_PROMPTS: prompts };
  return {
    GEMINI_TELEMETRY_ENABLED: "true",
    GEMINI_TELEMETRY_TARGET: "local",
    GEMINI_TELEMETRY_OTLP_ENDPOINT: token.otel_endpoint.replace(/\/+$/, ""),
    // The default is gRPC; Tempa's ingest is OTLP over HTTP.
    GEMINI_TELEMETRY_OTLP_PROTOCOL: "http",
    // JSON, so the token reaches Gemini as it is (`key=value` pairs would need their values percent-encoded).
    GEMINI_TELEMETRY_OTLP_HEADERS: JSON.stringify(token.headers),
    GEMINI_TELEMETRY_LOG_PROMPTS: prompts,
  };
}
