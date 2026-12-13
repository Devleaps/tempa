"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { LoginPolicy } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  DEFAULT_POLICY,
  MFA_HELP,
  PROVIDERS,
  PROVIDER_LABELS,
  cannotProveMfa,
  fromForm,
  policySummary,
  toForm,
} from "@/lib/login-policy";
import { buttonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail; // 409: the change would lock you out, and why
  }
  return "Something went wrong. Try again.";
}

/**
 * The tenant's login policy (TEMPA-067), for its platform owners: which logins may sign in, how long a web
 * sign-in and a CLI device login last, and whether the login must prove multi-factor authentication. tempa-api
 * refuses a change that would lock out the person making it (409, shown here).
 */
export function LoginPolicyView({ initial, custom }: { initial: LoginPolicy; custom: boolean }) {
  const [saved, setSaved] = useState(initial);
  const [isCustom, setIsCustom] = useState(custom);
  const [form, setForm] = useState(() => toForm(initial));
  const [invalid, setInvalid] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (policy: LoginPolicy | null) => api.updateTenantSettings({ login_policy: policy }),
    onSuccess: (result, sent) => {
      const now = result.platform.login_policy ?? DEFAULT_POLICY;
      setSaved(now);
      setIsCustom(sent !== null);
      setForm(toForm(now));
      setStatus(
        sent === null ? "Back to the defaults." : "Login policy saved. It applies from the next request.",
      );
    },
  });

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const result = fromForm(form);
    if ("error" in result) {
      setInvalid(result.error);
      return;
    }
    setInvalid(null);
    setStatus(null);
    save.mutate(result.policy);
  };

  const refusedForMfa = cannotProveMfa(form);
  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-4">
      <p className="text-sm text-fg-muted">
        {isCustom ? "Now: " : "Not set, the defaults apply: "}
        {policySummary(saved)}
      </p>
      <p role="status" aria-live="polite" className={status ? "text-sm text-fg" : "sr-only"}>
        {status}
      </p>
      {invalid || save.error ? (
        <p role="alert" className="rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {invalid ?? message(save.error)}
        </p>
      ) : null}

      <fieldset className="flex flex-col gap-2">
        <legend className={labelClass}>Logins that may sign in</legend>
        {PROVIDERS.map((p) => (
          <label key={p} className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              checked={form.providers[p]}
              onChange={(e) => setForm({ ...form, providers: { ...form.providers, [p]: e.target.checked } })}
              className="mt-1"
            />
            <span>
              <span className="font-medium text-fg">{PROVIDER_LABELS[p]}</span>
              <span className="block text-xs text-fg-muted">{MFA_HELP[p]}</span>
            </span>
          </label>
        ))}
      </fieldset>

      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          checked={form.requireMfa}
          onChange={(e) => setForm({ ...form, requireMfa: e.target.checked })}
          className="mt-1"
        />
        <span>
          <span className="font-medium text-fg">Require multi-factor authentication</span>
          <span className="block text-xs text-fg-muted">
            Only sign-ins whose login proved a second factor. Tempa does not ask for one itself.
          </span>
        </span>
      </label>
      {refusedForMfa.length ? (
        <p className="text-xs text-fg-muted">
          With MFA required, {refusedForMfa.map((p) => PROVIDER_LABELS[p]).join(" and ")} sign-ins are
          refused.
        </p>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label htmlFor="session-hours" className={labelClass}>
            Web sign-in lasts (hours, 1 to 24)
          </label>
          <input
            id="session-hours"
            inputMode="numeric"
            value={form.sessionHours}
            onChange={(e) => setForm({ ...form, sessionHours: e.target.value })}
            className={inputClass}
          />
        </div>
        <div>
          <label htmlFor="device-days" className={labelClass}>
            CLI devices log in again after (days, 1 to 90; empty: while used)
          </label>
          <input
            id="device-days"
            inputMode="numeric"
            placeholder="no limit"
            value={form.deviceDays}
            onChange={(e) => setForm({ ...form, deviceDays: e.target.value })}
            className={inputClass}
          />
        </div>
      </div>

      <p className="text-xs text-fg-muted">
        Sign-ins with a login you no longer allow stop at their next request or refresh. Tempa refuses a
        change that would lock you out.
      </p>
      <div className="flex gap-2">
        <button type="submit" className={buttonClass} disabled={save.isPending}>
          Save
        </button>
        {isCustom ? (
          <button
            type="button"
            className={secondaryButtonClass}
            disabled={save.isPending}
            onClick={() => {
              setStatus(null);
              save.mutate(null);
            }}
          >
            Back to the defaults
          </button>
        ) : null}
      </div>
    </form>
  );
}
