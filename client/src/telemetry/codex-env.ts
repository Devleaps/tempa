// Codex's OpenTelemetry settings (TEMPA-147). Codex reads `[otel]` from its user config before any hook runs, and
// takes only static headers there (config reference, read 2026-11-02), while Tempa's telemetry token expires. So
// nothing secret goes into config.toml: the rendered `codex` wrapper (render/codex.ts) asks
// `tempa otel-env --harness codex` for these lines at every start. They export the token as
// OTEL_EXPORTER_OTLP_HEADERS (Codex CLI 0.157.1's exporter sends it, TEMPA-149) and put `-c otel.*` overrides in
// front of the developer's arguments, which Codex applies. Pure.
import { shellQuote } from "../shell.js";
import { otlpHeaders } from "./copilot-env.js";
import type { TelemetryToken } from "./token.js";

/** The `-c` overrides that send this session's logs to Tempa; prompts only where the profile opts in. */
export function codexOtelOverrides(token: Pick<TelemetryToken, "otel_endpoint" | "telemetry">): string[] {
  const endpoint = `${token.otel_endpoint.replace(/\/+$/, "")}/v1/logs`;
  return [
    'otel.environment="tempa"',
    `otel.log_user_prompt=${token.telemetry.log_prompts ? "true" : "false"}`,
    `otel.exporter={otlp-http={endpoint=${JSON.stringify(endpoint)},protocol="binary"}}`,
  ];
}

/**
 * The lines `eval` runs inside the wrapper: the token in the environment, then the overrides before the
 * developer's own arguments (`"$@"` is the wrapper's). Nothing when the profile turns telemetry off.
 */
export function codexOtelLines(
  token: Pick<TelemetryToken, "otel_endpoint" | "headers" | "telemetry">,
): string[] {
  if (!token.telemetry.enabled) return [];
  const args = codexOtelOverrides(token).flatMap((o) => ["-c", shellQuote(o)]);
  return [
    `export OTEL_EXPORTER_OTLP_HEADERS=${shellQuote(otlpHeaders(token.headers))}`,
    `set -- ${args.join(" ")} "$@"`,
  ];
}
