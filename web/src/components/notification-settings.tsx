import type { NotificationKind, NotificationSettings, Weekday } from "@/lib/api-types";
import { WEEKDAYS, digestAvailable, kindNote, orderedKinds } from "@/lib/notifications";
import { Card, cn, inputClass, labelClass } from "./ui";

/**
 * The viewer's notification settings (TEMPA-279): one switch per kind of mail, the weekly digest's day, and a
 * notice when the installation sends no mail. Presentational: the view (notifications-view.tsx) saves.
 */
export function NotificationSettingsForm({
  settings,
  busy,
  onToggle,
  onReset,
  onDay,
}: {
  settings: NotificationSettings;
  busy: boolean;
  onToggle: (kind: NotificationKind, on: boolean) => void;
  onReset: (kind: NotificationKind) => void;
  onDay: (day: Weekday) => void;
}) {
  return (
    <div className="flex flex-col gap-6">
      {settings.mail_configured ? null : (
        <p role="note" className="rounded-md border border-warn/40 px-3 py-2 text-sm text-fg">
          This installation does not send e-mail yet, so Tempa sends you no notifications. Your choices are
          kept for when it does; an administrator of the installation sets up the mail transport.
        </p>
      )}
      <Card
        id="kinds"
        title="E-mails"
        description="Each goes only to people who can act on it in their part of the tree"
      >
        <ul className="flex flex-col divide-y divide-line">
          {orderedKinds(settings).map((kind) => {
            const id = `kind-${kind.kind}`;
            return (
              <li key={kind.kind} className="flex items-start gap-3 py-3 first:pt-0 last:pb-0">
                <input
                  id={id}
                  type="checkbox"
                  className="mt-1 h-4 w-4"
                  checked={kind.enabled}
                  disabled={!kind.available || busy}
                  onChange={(e) => onToggle(kind.kind, e.target.checked)}
                  aria-describedby={`${id}-description`}
                />
                <div className={cn("min-w-0 flex-1", !kind.available && "opacity-60")}>
                  <label htmlFor={id} className="text-sm font-medium text-fg">
                    {kind.label}
                  </label>
                  <p id={`${id}-description`} className="text-sm text-fg-muted">
                    {kind.description}
                  </p>
                  <p className="mt-0.5 text-xs text-fg-subtle">
                    {kindNote(kind)}
                    {kind.available && kind.chosen !== null ? (
                      <>
                        {" · "}
                        <button
                          type="button"
                          className="underline underline-offset-2 hover:text-fg"
                          disabled={busy}
                          onClick={() => onReset(kind.kind)}
                        >
                          Back to the default
                        </button>
                      </>
                    ) : null}
                  </p>
                </div>
              </li>
            );
          })}
        </ul>
      </Card>
      {digestAvailable(settings) ? (
        <Card
          id="digest"
          title="Weekly digest"
          description={`Sent on this day, in the morning (${settings.timezone}): counts per team, never names`}
        >
          <label htmlFor="digest-day" className={labelClass}>
            Day
          </label>
          <select
            id="digest-day"
            className={cn(inputClass, "max-w-xs")}
            value={settings.digest_day}
            disabled={busy}
            onChange={(e) => onDay(e.target.value as Weekday)}
          >
            {WEEKDAYS.map((day) => (
              <option key={day.value} value={day.value}>
                {day.label}
              </option>
            ))}
          </select>
        </Card>
      ) : null}
    </div>
  );
}
