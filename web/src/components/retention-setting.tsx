"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { createApiClient } from "@/lib/api";
import type { TelemetryRetentionSetting, TenantSettings } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  canChangeRetention,
  planLimitText,
  retentionEffect,
  retentionForm,
  retentionFromForm,
  retentionText,
} from "@/lib/retention";
import { Dialog } from "./dialog";
import { FormAlert } from "./form-alert";
import { buttonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

function sourceText(settings: TenantSettings): string {
  if (settings.platform.telemetry_retention) return "Set for this organisation.";
  if (settings.config.retention_days) return "From the config repository's tenant.yaml.";
  return "Not set: the installation's default applies, within the plan.";
}

/**
 * The telemetry retention (TEMPA-285) for platform owners of the whole tenant: the days that apply, the
 * plan's limit, and a form to keep telemetry for a shorter time. Save asks for confirmation, since a shorter
 * retention deletes older telemetry; the change is `PATCH /v1/tenant/settings` (audited by tempa-api), which
 * refuses more days than the plan allows.
 */
export function RetentionSetting({ initial }: { initial: TenantSettings }) {
  const [settings, setSettings] = useState(initial);
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState(() => retentionForm(initial.platform.telemetry_retention));
  const [invalid, setInvalid] = useState<string | null>(null);
  const [pending, setPending] = useState<{ value: TelemetryRetentionSetting | null } | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (value: TelemetryRetentionSetting | null) =>
      api.updateTenantSettings({ telemetry_retention: value }),
    onSuccess: (result) => {
      setSettings(result);
      setStatus("Saved: the telemetry retention.");
      setPending(null);
      setEditing(false);
    },
  });

  const retention = settings.retention;
  if (!retention) return null;
  const cap = retention.plan_days;
  const edit = () => {
    setForm(retentionForm(settings.platform.telemetry_retention));
    setInvalid(null);
    setStatus(null);
    save.reset();
    setEditing(true);
  };
  const ask = (value: TelemetryRetentionSetting | null) => {
    setInvalid(null);
    save.reset();
    setPending({ value });
  };

  return (
    <div className="flex flex-col gap-3">
      {status ? (
        <p role="status" className="text-sm text-fg-muted">
          {status}
        </p>
      ) : null}
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm">{retentionText(retention)}</p>
        {canChangeRetention(settings) && !editing ? (
          <button type="button" className={secondaryButtonClass} onClick={edit}>
            Edit
          </button>
        ) : null}
      </div>
      <p className="text-xs text-fg-muted">
        {planLimitText(retention)} {sourceText(settings)} Events are prompts, tool calls and decisions;
        aggregates are the metrics behind the dashboards.
      </p>
      {editing ? (
        <form
          className="flex flex-col gap-3"
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            const parsed = retentionFromForm(form, cap);
            if ("error" in parsed) return setInvalid(parsed.error);
            ask(parsed.value);
          }}
        >
          {invalid ? <FormAlert error={new Error(invalid)} /> : null}
          <div className="flex flex-wrap gap-4">
            <div className="flex flex-col gap-1">
              <label htmlFor="retention-events" className={labelClass}>
                Events, in days
              </label>
              <input
                id="retention-events"
                className={inputClass}
                inputMode="numeric"
                value={form.events}
                placeholder={String(retention.events_days)}
                onChange={(e) => setForm({ ...form, events: e.target.value })}
              />
            </div>
            <div className="flex flex-col gap-1">
              <label htmlFor="retention-aggregates" className={labelClass}>
                Aggregates, in days
              </label>
              <input
                id="retention-aggregates"
                className={inputClass}
                inputMode="numeric"
                value={form.aggregates}
                placeholder={String(retention.aggregates_days)}
                onChange={(e) => setForm({ ...form, aggregates: e.target.value })}
              />
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="submit" className={buttonClass}>
              Save
            </button>
            {settings.platform.telemetry_retention ? (
              <button type="button" className={secondaryButtonClass} onClick={() => ask(null)}>
                Use the default
              </button>
            ) : null}
            <button type="button" className={secondaryButtonClass} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      ) : null}
      <Dialog
        open={pending !== null}
        onClose={() => setPending(null)}
        title="Change the telemetry retention?"
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setPending(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={buttonClass}
              disabled={save.isPending}
              onClick={() => pending && save.mutate(pending.value)}
            >
              {save.isPending ? "Saving…" : "Save"}
            </button>
          </>
        }
      >
        <p>{pending ? retentionEffect(pending.value, retention) : null}</p>
        <p className="mt-2 text-xs text-fg-muted">The change is recorded in the audit log.</p>
        <div className="mt-3">
          <FormAlert error={save.error} />
        </div>
      </Dialog>
    </div>
  );
}
