/**
 * The telemetry retention setting (TEMPA-285): how many days telemetry is kept, never longer than the plan.
 * Pure helpers for the form in components/retention-setting.tsx; tempa-api checks the same rules again.
 */
import type { RetentionStatus, TelemetryRetentionSetting, TenantSettings } from "./api-types";

export const MAX_DAYS = 3650;

/** The form as typed: a number of days per kind, empty for "not set here". */
export interface RetentionForm {
  events: string;
  aggregates: string;
}

export function retentionForm(chosen: TelemetryRetentionSetting | null | undefined): RetentionForm {
  return {
    events: chosen?.events_days ? String(chosen.events_days) : "",
    aggregates: chosen?.aggregates_days ? String(chosen.aggregates_days) : "",
  };
}

function days(text: string, what: string, cap: number | null): { value: number | null } | { error: string } {
  const trimmed = text.trim();
  if (!trimmed) return { value: null };
  if (!/^\d+$/.test(trimmed)) return { error: `${what}: a whole number of days.` };
  const value = Number(trimmed);
  const most = cap ?? MAX_DAYS;
  if (value < 1 || value > most) {
    return {
      error:
        cap === null
          ? `${what}: between 1 and ${MAX_DAYS} days.`
          : `${what}: between 1 and ${cap} days; your plan keeps telemetry for at most ${cap} days.`,
    };
  }
  return { value };
}

/** The setting from the form, or what is wrong with it. Both empty is not a setting: use the default. */
export function retentionFromForm(
  form: RetentionForm,
  cap: number | null,
): { value: TelemetryRetentionSetting } | { error: string } {
  const events = days(form.events, "Events", cap);
  if ("error" in events) return events;
  const aggregates = days(form.aggregates, "Aggregates", cap);
  if ("error" in aggregates) return aggregates;
  if (events.value === null && aggregates.value === null) {
    return { error: "Fill in at least one number of days, or use the default." };
  }
  return { value: { events_days: events.value, aggregates_days: aggregates.value } };
}

/** What saving does, for the confirmation: shorter means older telemetry is deleted. */
export function retentionEffect(
  value: TelemetryRetentionSetting | null,
  current: RetentionStatus | undefined,
): string {
  if (value === null) {
    return "The retention goes back to the config repository's tenant.yaml, or else the installation's default, within the plan.";
  }
  const parts = [
    value.events_days !== null ? `events ${value.events_days} days` : null,
    value.aggregates_days !== null ? `aggregates ${value.aggregates_days} days` : null,
  ].filter(Boolean);
  const shorter =
    current !== undefined &&
    ((value.events_days !== null && value.events_days < current.events_days) ||
      (value.aggregates_days !== null && value.aggregates_days < current.aggregates_days));
  const deletion = shorter
    ? " Telemetry older than that is deleted by the daily retention clean-up and cannot be brought back."
    : "";
  return `Telemetry is kept for ${parts.join(" and ")}.${deletion}`;
}

/** The retention that applies, in a sentence. */
export function retentionText(status: RetentionStatus): string {
  return `Events ${status.events_days} days, aggregates ${status.aggregates_days} days.`;
}

/** The plan's limit, in a sentence. */
export function planLimitText(status: RetentionStatus): string {
  if (status.exempt) return "This installation's own organisation is not limited by a plan.";
  return status.plan_days === null
    ? `The ${status.plan} plan has no fixed limit.`
    : `The ${status.plan} plan keeps telemetry for at most ${status.plan_days} days.`;
}

export function canChangeRetention(settings: TenantSettings): boolean {
  return settings.editable.includes("telemetry_retention") && settings.retention !== undefined;
}
