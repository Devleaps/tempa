// GitHub Copilot's OpenTelemetry settings (TEMPA-165), from the Copilot CLI command reference, "OpenTelemetry
// monitoring" (read 2026-11-01). Copilot takes the endpoint, protocol and content capture only from its environment
// (or VS Code and managed settings), so `tempa otel-env --harness copilot` prints them per repo and the rendered
// `copilot` wrapper (render/copilot.ts) evaluates them before each start. The token comes from the
// `telemetry.headersProvider` in `~/.copilot/settings.json`, which Copilot runs every 29 minutes; the token in
// OTEL_EXPORTER_OTLP_HEADERS only covers a Copilot without that provider. Pure.
import { shellQuote } from "../shell.js";
import type { TelemetryToken } from "./token.js";

/** Read by `tempa otel-headers --harness copilot`, which Copilot starts in the home directory. */
export const REPO_DIR_VARIABLE = "TEMPA_REPO_DIR";

/** The token's headers as OTEL_EXPORTER_OTLP_HEADERS: `key=value` pairs, values percent-encoded (W3C baggage). */
export function otlpHeaders(headers: Record<string, string>): string {
  return Object.entries(headers)
    .map(([key, value]) => `${key}=${encodeURIComponent(value)}`)
    .join(",");
}

/** What Copilot needs to export to Tempa from the repo in `repoDir`; nothing when the profile turns it off. */
export function copilotOtelEnv(
  token: Pick<TelemetryToken, "otel_endpoint" | "headers" | "telemetry">,
  repoDir: string,
): Record<string, string> {
  if (!token.telemetry.enabled) return {};
  return {
    COPILOT_OTEL_ENABLED: "true",
    COPILOT_OTEL_EXPORTER_TYPE: "otlp-http",
    // The default is http/json; Tempa's ingest prefers protobuf.
    OTEL_EXPORTER_OTLP_PROTOCOL: "http/protobuf",
    OTEL_EXPORTER_OTLP_ENDPOINT: token.otel_endpoint,
    OTEL_EXPORTER_OTLP_HEADERS: otlpHeaders(token.headers),
    OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE: "delta",
    // Prompts, responses and tool content only where the profile opts in; ingest drops them otherwise as well.
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT: token.telemetry.log_prompts ? "true" : "false",
    [REPO_DIR_VARIABLE]: repoDir,
  };
}

/** `export KEY=value` lines for `eval` in a POSIX shell. */
export function shellExports(env: Record<string, string>): string[] {
  return Object.entries(env).map(([key, value]) => `export ${key}=${shellQuote(value)}`);
}
