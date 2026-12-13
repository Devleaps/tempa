/** The viewer's notification settings (TEMPA-279): what the page says about each kind and the digest day. */
import type { NotificationKindSetting, NotificationSettings, Weekday } from "./api-types";

export const WEEKDAYS: readonly { value: Weekday; label: string }[] = [
  { value: "monday", label: "Monday" },
  { value: "tuesday", label: "Tuesday" },
  { value: "wednesday", label: "Wednesday" },
  { value: "thursday", label: "Thursday" },
  { value: "friday", label: "Friday" },
  { value: "saturday", label: "Saturday" },
  { value: "sunday", label: "Sunday" },
];

/** The line under a kind: whether it follows the default of the viewer's roles or their own choice. */
export function kindNote(kind: NotificationKindSetting): string {
  if (!kind.available) return "Not for your roles";
  const fallback = kind.default ? "on" : "off";
  if (kind.chosen === null) return `Default for your roles (${fallback})`;
  return `Your choice; the default for your roles is ${fallback}`;
}

/** The kinds the viewer can get first, in the server's order. */
export function orderedKinds(settings: NotificationSettings): NotificationKindSetting[] {
  return [...settings.kinds.filter((k) => k.available), ...settings.kinds.filter((k) => !k.available)];
}

/** Whether the digest day matters to the viewer: they can get the weekly digest. */
export function digestAvailable(settings: NotificationSettings): boolean {
  return settings.kinds.some((k) => k.kind === "weekly_digest" && k.available);
}
