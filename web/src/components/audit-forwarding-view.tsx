"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { createApiClient } from "@/lib/api";
import type { AuditForwarding, AuditForwardingState, TenantSecretList } from "@/lib/api-types";
import {
  KIND_LABELS,
  SECRET_NAMES,
  type ForwardingForm,
  type ForwardingSave,
  forwardingForm,
  forwardingFromForm,
  forwardingStatus,
  saveEffect,
} from "@/lib/audit-forwarding";
import { BFF_PREFIX } from "@/lib/bff";
import { formatDateTime } from "@/lib/format";
import { ConfirmDialog, Dialog } from "./dialog";
import { FormAlert } from "./form-alert";
import {
  Badge,
  EmptyState,
  Mono,
  buttonClass,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

const KEY = ["audit-forwarding"];

/**
 * Store the secret first (tempa-api refuses a destination without it), then set the destination.
 * `onStored` runs once the secret is stored, so a refused destination does not ask for it again.
 */
async function saveForwarding(
  save: ForwardingSave,
  onStored: (name: string) => void,
): Promise<AuditForwardingState> {
  if (save.secret) {
    await api.setSecret(save.secret.name, save.secret.value);
    onStored(save.secret.name);
  }
  return api.setAuditForwarding(save.body);
}

function Facts({ f, interval }: { f: AuditForwarding; interval: number }) {
  const rows: [string, ReactNode][] = [
    ["Kind", KIND_LABELS[f.kind]],
    ["URL", <Mono key="url">{f.url}</Mono>],
    [
      f.kind === "otlp" ? "Headers" : "Signing secret",
      f.has_secret ? (
        <>
          Set (<Mono>{f.secret_name}</Mono>). The value is never shown.
        </>
      ) : (
        <>
          Not stored (<Mono>{f.secret_name}</Mono>).
        </>
      ),
    ],
    ["Delivery", f.enabled ? "On" : "Paused"],
    ["Last delivery", f.last_success_at ? formatDateTime(f.last_success_at) : "None yet"],
    ["Entries waiting", String(f.pending)],
    ["Failures in a row", String(f.failures)],
    ...(f.last_error ? [["Last error", f.last_error] as [string, ReactNode]] : []),
    ...(f.next_attempt_at ? [["Next try", formatDateTime(f.next_attempt_at)] as [string, ReactNode]] : []),
    ["Changed", `${formatDateTime(f.updated_at)}${f.updated_by ? ` by ${f.updated_by}` : ""}`],
    ["Delivery job", interval > 0 ? `every ${interval} seconds` : "off on this installation"],
  ];
  return (
    <dl className="grid grid-cols-1 gap-x-4 gap-y-2 text-sm sm:grid-cols-[12rem_1fr]">
      {rows.map(([term, value]) => (
        <div key={term} className="contents">
          <dt className="text-fg-muted">{term}</dt>
          <dd className="min-w-0 break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function FormFields({
  form,
  setForm,
  existing,
  stored,
}: {
  form: ForwardingForm;
  setForm: (form: ForwardingForm) => void;
  existing: AuditForwarding | null;
  stored: ReadonlySet<string>;
}) {
  const secretStored = stored.has(SECRET_NAMES[form.kind]);
  const keep = secretStored ? " One is stored: leave this empty to keep it." : "";
  return (
    <>
      <fieldset className="flex flex-col gap-1">
        <legend className={labelClass}>Kind</legend>
        {(["webhook", "otlp"] as const).map((kind) => (
          <label key={kind} className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name="forwarding-kind"
              value={kind}
              checked={form.kind === kind}
              onChange={() => setForm({ ...form, kind })}
            />
            {KIND_LABELS[kind]}
          </label>
        ))}
      </fieldset>
      <div className="flex flex-col gap-1">
        <label htmlFor="forwarding-url" className={labelClass}>
          {form.kind === "otlp" ? "Logs URL (ends in /v1/logs)" : "Webhook URL"}
        </label>
        <input
          id="forwarding-url"
          className={inputClass}
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          placeholder={
            form.kind === "otlp" ? "https://otel.example.com/v1/logs" : "https://siem.example.com/tempa"
          }
          value={form.url}
          onChange={(e) => setForm({ ...form, url: e.target.value })}
          aria-describedby="forwarding-url-help"
        />
        <p id="forwarding-url-help" className="text-xs text-fg-muted">
          https on port 443, a public host, no credentials or query string.
        </p>
      </div>
      {form.kind === "otlp" ? (
        <div className="flex flex-col gap-1">
          <label htmlFor="forwarding-headers" className={labelClass}>
            Headers to send
          </label>
          <textarea
            id="forwarding-headers"
            className={`${inputClass} min-h-20 font-mono`}
            autoComplete="off"
            spellCheck={false}
            placeholder="Authorization: Bearer …"
            value={form.headers}
            onChange={(e) => setForm({ ...form, headers: e.target.value })}
            aria-describedby="forwarding-headers-help"
          />
          <p id="forwarding-headers-help" className="text-xs text-fg-muted">
            One Name: value per line. Stored encrypted as audit_otlp_credential and never shown again.{keep}
          </p>
        </div>
      ) : (
        <div className="flex flex-col gap-1">
          <label htmlFor="forwarding-secret" className={labelClass}>
            Signing secret
          </label>
          <input
            id="forwarding-secret"
            className={inputClass}
            type="password"
            autoComplete="new-password"
            spellCheck={false}
            value={form.secret}
            onChange={(e) => setForm({ ...form, secret: e.target.value })}
            aria-describedby="forwarding-secret-help"
          />
          <p id="forwarding-secret-help" className="text-xs text-fg-muted">
            At least 16 characters (openssl rand -base64 32); your receiver checks the Tempa-Signature header
            with it. Stored encrypted as audit_webhook_secret and never shown again.{keep}
          </p>
        </div>
      )}
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={form.enabled}
          onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
        />
        Deliver now (untick to pause)
      </label>
      <fieldset className="flex flex-col gap-1">
        <legend className={labelClass}>Start from</legend>
        {(
          [
            ...(existing ? [["keep", "Where delivery is now"] as const] : []),
            ["now", "The next entry"],
            ["beginning", "The first entry: the whole audit log"],
          ] as const
        ).map(([value, label]) => (
          <label key={value} className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name="forwarding-start"
              value={value}
              checked={form.start === value}
              onChange={() => setForm({ ...form, start: value })}
            />
            {label}
          </label>
        ))}
      </fieldset>
    </>
  );
}

/**
 * Audit forwarding to a SIEM (TEMPA-133) for platform owners of the whole tenant: the destination (a signed
 * webhook or an OTLP logs endpoint), its state and last delivery, a form to set or change it and Remove
 * (confirmed). The secret is write-only: the page says whether one is stored, never what it is. Saving stores
 * the secret first when one was typed, then the destination; tempa-api's refusal shows as its message.
 */
export function AuditForwardingView({
  initial,
  secrets,
}: {
  initial: AuditForwardingState;
  /** The tenant's secrets (metadata only); null when they could not be read. */
  secrets: TenantSecretList | null;
}) {
  const queryClient = useQueryClient();
  const { data } = useQuery({ queryKey: KEY, queryFn: () => api.auditForwarding(), initialData: initial });
  const existing = data.forwarding;
  const [stored, setStored] = useState<ReadonlySet<string>>(
    () =>
      new Set([
        ...(secrets?.secrets.filter((s) => s.has_value).map((s) => s.name) ?? []),
        ...(existing?.has_secret ? [existing.secret_name] : []),
      ]),
  );
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<ForwardingForm>(() => forwardingForm(existing));
  const [invalid, setInvalid] = useState<string | null>(null);
  const [pending, setPending] = useState<ForwardingSave | null>(null);
  const [removing, setRemoving] = useState(false);
  const [status, setStatus] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (sent: ForwardingSave) =>
      saveForwarding(sent, (name) => setStored((before) => new Set([...before, name]))),
    onSuccess: (result) => {
      queryClient.setQueryData(KEY, result);
      setForm(forwardingForm(result.forwarding));
      setPending(null);
      setEditing(false);
      setStatus(`Saved: the destination is ${result.forwarding?.host ?? "set"}.`);
    },
    // A secret stored before the destination was refused changes has_secret: read the state again.
    onError: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  const remove = useMutation({
    mutationFn: () => api.removeAuditForwarding(),
    onSuccess: () => {
      setRemoving(false);
      setEditing(false);
      setStatus("Removed: the audit log is no longer forwarded. Its secret stays stored.");
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });

  const storeOff = secrets !== null && !secrets.store.enabled;
  const state = forwardingStatus(existing, data.interval_seconds);
  const edit = () => {
    setForm(forwardingForm(existing));
    setInvalid(null);
    setStatus(null);
    save.reset();
    setEditing(true);
  };

  return (
    <div className="flex flex-col gap-4">
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {existing ? (
        <>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="flex min-w-0 flex-col gap-1">
              <div>
                <Badge tone={state.tone}>{state.label}</Badge>
              </div>
              <p className="text-sm">{state.detail}</p>
            </div>
            {!editing ? (
              <div className="flex flex-wrap gap-2">
                <button type="button" className={secondaryButtonClass} onClick={edit} disabled={storeOff}>
                  Change
                </button>
                <button
                  type="button"
                  className={dangerButtonClass}
                  onClick={() => {
                    remove.reset();
                    setRemoving(true);
                  }}
                >
                  Remove
                </button>
              </div>
            ) : null}
          </div>
          <Facts f={existing} interval={data.interval_seconds} />
        </>
      ) : !editing ? (
        <EmptyState title="The audit log is not forwarded">
          Send every audit entry to your SIEM as it is written: a webhook signed with HMAC-SHA256, or an
          OTLP/HTTP logs endpoint. Delivery is at least once; receivers dedupe on each entry&apos;s hash.
          {storeOff ? null : (
            <span className="mt-3 block">
              <button type="button" className={buttonClass} onClick={edit}>
                Set a destination
              </button>
            </span>
          )}
        </EmptyState>
      ) : null}
      {storeOff ? (
        <p className="rounded-md border border-warn/40 px-3 py-2 text-sm">
          The secret store is not configured on this installation (TEMPA_SECRETS_KEK), so the
          destination&apos;s secret cannot be stored and a destination cannot be set or changed. Ask your
          operator.
        </p>
      ) : null}
      {editing ? (
        <form
          className="flex flex-col gap-3 rounded-lg border border-line p-4"
          noValidate
          aria-label={existing ? "Change the destination" : "Set a destination"}
          onSubmit={(e) => {
            e.preventDefault();
            const parsed = forwardingFromForm(form, stored, existing);
            if ("error" in parsed) return setInvalid(parsed.error);
            setInvalid(null);
            save.reset();
            setPending(parsed);
          }}
        >
          {invalid ? <FormAlert error={new Error(invalid)} /> : null}
          <FormFields form={form} setForm={setForm} existing={existing} stored={stored} />
          <div className="flex flex-wrap gap-2">
            <button type="submit" className={buttonClass}>
              Save
            </button>
            <button type="button" className={secondaryButtonClass} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      ) : null}
      <Dialog
        open={pending !== null}
        onClose={() => setPending(null)}
        title={existing ? "Change where the audit log goes?" : "Forward the audit log?"}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setPending(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={buttonClass}
              disabled={save.isPending}
              onClick={() => pending && save.mutate(pending)}
            >
              {save.isPending ? "Saving…" : "Save"}
            </button>
          </>
        }
      >
        <p>{pending ? saveEffect(pending.body, existing) : null}</p>
        {pending?.secret ? (
          <p className="mt-2 text-xs text-fg-muted">
            The new {pending.secret.name} is stored first and replaces the one stored before.
          </p>
        ) : null}
        <div className="mt-3">
          <FormAlert error={save.error} />
        </div>
      </Dialog>
      <ConfirmDialog
        open={removing}
        title="Stop forwarding the audit log?"
        confirmLabel={remove.isPending ? "Removing…" : "Remove"}
        busy={remove.isPending}
        onConfirm={() => remove.mutate()}
        onCancel={() => setRemoving(false)}
      >
        <p>
          Tempa stops sending audit entries to {existing?.host} and forgets the destination. Entries that were
          not delivered yet are not sent. The secret stays stored; the change is recorded in the audit log.
        </p>
        <div className="mt-3">
          <FormAlert error={remove.error} />
        </div>
      </ConfirmDialog>
    </div>
  );
}
