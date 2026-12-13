import { ApiErrorState } from "@/components/api-error";
import { EmptyState } from "@/components/ui";
import type { ApiError } from "@/lib/api";

/**
 * A section that reads Tempa's telemetry store (TEMPA-330) when the store did not answer: an installation that
 * sends its telemetry to its own OTEL product only (`TEMPA_TELEMETRY_STORE=none`) says so, one without a store
 * or with one that is down says that; anything else is the usual error.
 */
export function TelemetryError({ error, reads, what }: { error: ApiError; reads: string; what: string }) {
  if (error.telemetryElsewhere) {
    return (
      <EmptyState title="Telemetry goes to your own OTEL product">
        This installation sends its telemetry to the OTEL product your organisation chose (Azure Monitor,
        Elastic, Datadog, Grafana, Splunk, ...) and keeps none in Tempa, so {reads} has nothing to show here.
        Look there for it. Enrolment, devices and the config work as usual.
      </EmptyState>
    );
  }
  if (error.status === 503) {
    return (
      <EmptyState title="No telemetry yet">
        {capitalised(reads)} reads Tempa&apos;s telemetry store, which is not configured or not reachable.
      </EmptyState>
    );
  }
  return <ApiErrorState error={error} what={what} />;
}

function capitalised(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
