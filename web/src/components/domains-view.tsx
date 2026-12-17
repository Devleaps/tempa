"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { DomainList, JoinPolicy, TenantDomain } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { POLICY_HELP, POLICY_LABELS, checkMessage, looksLikeDomain } from "@/lib/domains";
import { Dialog } from "./dialog";
import { NodePicker, type PickerNode } from "./node-picker";
import { DomainsTable } from "./domain-tables";
import { buttonClass, dangerButtonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["domains"];

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * The tenant's verified e-mail domains (TEMPA-065), for its platform owners: add a domain, publish the TXT
 * record it shows, verify it, and choose what a sign-in with a verified address there does. Reads and writes
 * through TanStack Query and the BFF proxy; the server renders the first state.
 */
export function DomainsView({
  initial,
  nodes,
}: {
  initial: DomainList;
  /** The tenant's nodes (id and name), for the node people join. */
  nodes: readonly PickerNode[];
}) {
  const queryClient = useQueryClient();
  const { data, error } = useQuery({ queryKey: KEY, queryFn: () => api.domains(), initialData: initial });
  const [status, setStatus] = useState<string | null>(null);
  const [newDomain, setNewDomain] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [editing, setEditing] = useState<TenantDomain | null>(null);
  const [removing, setRemoving] = useState<TenantDomain | null>(null);

  const done = (text: string) => {
    setStatus(text);
    void queryClient.invalidateQueries({ queryKey: KEY });
  };

  const add = useMutation({
    mutationFn: (domain: string) => api.addDomain(domain),
    onSuccess: (result) => {
      setNewDomain("");
      done(`${result.domain.domain} added. Publish its TXT record, then verify it.`);
    },
  });
  const verify = useMutation({
    mutationFn: (domain: TenantDomain) => api.verifyDomain(domain.domain),
    onSuccess: (result) => done(checkMessage(result)),
  });
  const remove = useMutation({
    mutationFn: (domain: TenantDomain) => api.removeDomain(domain.domain),
    onSuccess: (result) => {
      setRemoving(null);
      done(`${result.removed} removed: nobody joins through it any more.`);
    },
  });

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!looksLikeDomain(newDomain)) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    add.mutate(newDomain.trim());
  };

  const failure = add.error ?? verify.error ?? error;
  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="mb-3 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {failure ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(failure)}
        </p>
      ) : null}

      <DomainsTable
        domains={data.domains}
        busy={verify.isPending ? (verify.variables?.domain ?? null) : null}
        onVerify={(d) => {
          add.reset();
          verify.mutate(d);
        }}
        onSettings={setEditing}
        onRemove={setRemoving}
      />

      <form onSubmit={submit} className="mt-4 grid gap-3 sm:grid-cols-[1fr_auto]" noValidate>
        <div>
          <label htmlFor="domain-name" className={labelClass}>
            Add a domain
          </label>
          <input
            id="domain-name"
            placeholder="acme.com"
            autoComplete="off"
            value={newDomain}
            onChange={(e) => setNewDomain(e.target.value)}
            aria-invalid={invalid}
            aria-describedby={invalid ? "domain-name-error" : "domain-name-help"}
            className={inputClass}
          />
          {invalid ? (
            <p id="domain-name-error" className="mt-1 text-xs text-err">
              Enter a domain name, for example acme.com.
            </p>
          ) : (
            <p id="domain-name-help" className="mt-1 text-xs text-fg-muted">
              The part after the @ in your people&apos;s work e-mail. Public mail domains (gmail.com,
              outlook.com, …) are not accepted.
            </p>
          )}
        </div>
        <div className="flex items-start sm:pt-5">
          <button type="submit" className={buttonClass} disabled={add.isPending}>
            Add
          </button>
        </div>
      </form>
      <p className="mt-3 text-xs text-fg-muted">
        {data.recheck_hours
          ? `Verified domains are checked again every ${data.recheck_hours} hours; when the record is gone, joining through the domain stops.`
          : "Verified domains are not checked again automatically on this installation."}{" "}
        Joining only works for addresses the login provider verified (Google, GitHub, an e-mail link), never
        for Microsoft Entra sign-ins: a mapped Entra directory brings its people already.
      </p>

      <PolicyDialog
        key={editing?.domain ?? "none"}
        domain={editing}
        nodes={nodes}
        onClose={() => setEditing(null)}
        onSaved={(d) => {
          setEditing(null);
          done(`Joining through ${d.domain}: ${POLICY_LABELS[d.join_policy].toLowerCase()}.`);
        }}
      />

      <Dialog
        open={removing !== null}
        onClose={() => setRemoving(null)}
        title="Remove this domain?"
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setRemoving(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={dangerButtonClass}
              disabled={remove.isPending}
              onClick={() => removing && remove.mutate(removing)}
            >
              Remove
            </button>
          </>
        }
      >
        <p>
          Nobody joins through {removing?.domain} any more. Roles people already got through it stay. Adding
          it again gives it a new TXT value.
        </p>
        {remove.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(remove.error)}
          </p>
        ) : null}
      </Dialog>
    </>
  );
}

function PolicyDialog({
  domain,
  nodes,
  onClose,
  onSaved,
}: {
  domain: TenantDomain | null;
  nodes: readonly PickerNode[];
  onClose: () => void;
  onSaved: (domain: TenantDomain) => void;
}) {
  const [policy, setPolicy] = useState<JoinPolicy>(domain?.join_policy ?? "off");
  const [node, setNode] = useState<string>(domain?.default_node ?? "");
  const save = useMutation({
    mutationFn: () =>
      api.setDomainPolicy(domain!.domain, {
        join_policy: policy,
        ...(node ? { default_node: node } : {}),
      }),
    onSuccess: (result) => onSaved(result.domain),
  });
  return (
    <Dialog
      open={domain !== null}
      onClose={onClose}
      title={domain ? `Joining through ${domain.domain}` : ""}
      description="Only for people whose login provider verified their address at this domain."
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={save.isPending || (policy !== "off" && !node)}
            onClick={() => save.mutate()}
          >
            Save
          </button>
        </>
      }
    >
      <fieldset className="flex flex-col gap-2">
        <legend className={labelClass}>When someone signs in</legend>
        {(Object.keys(POLICY_LABELS) as JoinPolicy[]).map((p) => (
          <label key={p} className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="join-policy"
              value={p}
              checked={policy === p}
              onChange={() => setPolicy(p)}
              className="mt-1"
            />
            <span>
              <span className="font-medium text-fg">{POLICY_LABELS[p]}</span>
              <span className="block text-xs text-fg-muted">{POLICY_HELP[p]}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="mt-4">
        <label htmlFor="join-node" className={labelClass}>
          Node they join (as developer)
        </label>
        <NodePicker
          id="join-node"
          nodes={nodes}
          value={node}
          onChange={setNode}
          placeholder="Choose a node"
        />
      </div>
      {domain && domain.status !== "verified" ? (
        <p className="mt-3 text-xs text-fg-muted">
          The domain is not verified: this takes effect once it is.
        </p>
      ) : null}
      {save.error ? (
        <p role="alert" className="mt-3 text-sm text-err">
          {message(save.error)}
        </p>
      ) : null}
    </Dialog>
  );
}
