"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { createApiClient } from "@/lib/api";
import { BFF_PREFIX } from "@/lib/bff";
import {
  type GitConnection,
  type GitConnectionBody,
  type GitConnectionList,
  connectionFromForm,
  connectionStatus,
} from "@/lib/trail-checks";
import { ConfirmDialog } from "./dialog";
import { FormAlert } from "./form-alert";
import {
  Badge,
  EmptyState,
  buttonClass,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
} from "./ui";

const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["git-connections"];
const EMPTY = { organization: "", token: "", enabled: true };

interface Save {
  body: GitConnectionBody;
  token: string | null;
}

/** The token goes to the secret store first: tempa-api refuses a connection without one. */
async function saveConnection({ body, token }: Save): Promise<GitConnectionList> {
  if (token) await api.setSecret(`pull_request_token:${body.organization}`, token);
  return api.setGitConnection(body);
}

/**
 * The organisations whose pull requests get the decision trail check: connect one with a token (write-only,
 * never shown), pause it, replace its token, remove it.
 */
export function GitConnectionsView({ initial, storeOff }: { initial: GitConnectionList; storeOff: boolean }) {
  const queryClient = useQueryClient();
  const { data } = useQuery({ queryKey: KEY, queryFn: () => api.gitConnections(), initialData: initial });
  const [form, setForm] = useState<typeof EMPTY | null>(null);
  const [invalid, setInvalid] = useState<string | null>(null);
  const [removing, setRemoving] = useState<GitConnection | null>(null);
  const save = useMutation({
    mutationFn: saveConnection,
    onSuccess: (result) => {
      queryClient.setQueryData(KEY, result);
      setForm(null);
    },
    onError: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  const remove = useMutation({
    mutationFn: (id: string) => api.removeGitConnection(id),
    onSuccess: () => setRemoving(null),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  const edit = (next: typeof EMPTY) => {
    setInvalid(null);
    save.reset();
    setForm(next);
  };
  return (
    <div className="flex flex-col gap-4">
      {storeOff ? (
        <p className="rounded-md border border-warn/40 px-3 py-2 text-sm">
          The secret store is not configured on this installation (TEMPA_SECRETS_KEK), so no token can be
          stored. Ask your operator.
        </p>
      ) : null}
      {data.connections.map((c) => {
        const state = connectionStatus(c, data.interval_seconds);
        return (
          <div key={c.id} className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0 text-sm">
              <p className="font-medium break-words">dev.azure.com/{c.organization}</p>
              <p className="mt-1 flex flex-wrap items-baseline gap-2">
                <Badge tone={state.tone}>{state.label}</Badge> {state.detail}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={secondaryButtonClass}
                onClick={() => edit({ organization: c.organization, token: "", enabled: c.enabled })}
              >
                Change
              </button>
              <button
                type="button"
                className={dangerButtonClass}
                onClick={() => {
                  remove.reset();
                  setRemoving(c);
                }}
              >
                Remove
              </button>
            </div>
          </div>
        );
      })}
      {!data.connections.length && !form ? (
        <EmptyState title="No organisation is connected">
          Connect an Azure DevOps organisation to post the check on its pull requests.
        </EmptyState>
      ) : null}
      {form ? (
        <form
          className="flex flex-col gap-3 rounded-lg border border-line p-4"
          noValidate
          aria-label="Connect an organisation"
          onSubmit={(e) => {
            e.preventDefault();
            const name = form.organization.trim().toLowerCase();
            const stored = data.connections.some((c) => c.organization === name && c.has_secret);
            const parsed = connectionFromForm(form, stored);
            if ("error" in parsed) return setInvalid(parsed.error);
            setInvalid(null);
            save.mutate(parsed);
          }}
        >
          <FormAlert error={invalid ? new Error(invalid) : save.error} />
          <div className="flex flex-col gap-1">
            <label htmlFor="connection-organization" className={labelClass}>
              Azure DevOps organisation
            </label>
            <input
              id="connection-organization"
              className={inputClass}
              autoComplete="off"
              spellCheck={false}
              placeholder="example"
              value={form.organization}
              onChange={(e) => setForm({ ...form, organization: e.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="connection-token" className={labelClass}>
              Personal access token
            </label>
            <input
              id="connection-token"
              className={inputClass}
              type="password"
              autoComplete="new-password"
              spellCheck={false}
              value={form.token}
              onChange={(e) => setForm({ ...form, token: e.target.value })}
              aria-describedby="connection-token-help"
            />
            <p id="connection-token-help" className="text-xs text-fg-muted">
              With the scopes Code (read) and Code (status), of an account that may contribute to pull
              requests. Stored encrypted and never shown again; leave it empty to keep the one that is stored.
            </p>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={form.enabled}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
            />
            Check pull requests (untick to pause)
          </label>
          <div className="flex flex-wrap gap-2">
            <button type="submit" className={buttonClass} disabled={save.isPending || storeOff}>
              {save.isPending ? "Saving…" : "Save"}
            </button>
            <button type="button" className={secondaryButtonClass} onClick={() => setForm(null)}>
              Cancel
            </button>
          </div>
        </form>
      ) : storeOff ? null : (
        <div>
          <button type="button" className={buttonClass} onClick={() => edit(EMPTY)}>
            Connect an organisation
          </button>
        </div>
      )}
      <ConfirmDialog
        open={removing !== null}
        title="Stop checking these pull requests?"
        confirmLabel={remove.isPending ? "Removing…" : "Remove"}
        busy={remove.isPending}
        onConfirm={() => removing && remove.mutate(removing.id)}
        onCancel={() => setRemoving(null)}
      >
        <p>
          Tempa no longer looks at the pull requests of {removing?.organization}. Where a branch policy
          requires the check, pull requests wait for it: remove the policy first. What the check said and the
          declarations stay; the token stays stored.
        </p>
        <div className="mt-3">
          <FormAlert error={remove.error} />
        </div>
      </ConfirmDialog>
    </div>
  );
}
