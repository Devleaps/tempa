"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { LibraryPackSummary, PackSubscription, SubscriptionList } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  STATUS_TONE,
  draftLink,
  proposalSummary,
  sourceLabel,
  statusText,
  subscribablePacks,
} from "@/lib/subscriptions";
import { Dialog } from "./dialog";
import { NodePicker, type PickerNode } from "./node-picker";
import {
  Badge,
  EmptyState,
  Mono,
  TableFrame,
  buttonClass,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
  td,
  th,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["subscriptions"];

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * The tenant's library pack subscriptions (TEMPA-118) on the Config page: which pack is pinned on which node,
 * its drafts and update proposals; platform owners subscribe (a draft to review), unsubscribe and look for
 * updates. The Library page (TEMPA-121, library-view.tsx) browses the packs and adds them with every option.
 */
export function SubscriptionsView({
  initial,
  packs,
  nodes,
  canEdit,
}: {
  initial: SubscriptionList;
  packs: LibraryPackSummary[];
  nodes: readonly PickerNode[];
  canEdit: boolean;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { data, error } = useQuery({
    queryKey: KEY,
    queryFn: () => api.subscriptions(),
    initialData: initial,
  });
  const [status, setStatus] = useState<string | null>(null);
  const [pack, setPack] = useState("");
  const [node, setNode] = useState("");
  const [adopt, setAdopt] = useState(false);
  const [ending, setEnding] = useState<PackSubscription | null>(null);

  const refresh = () => void queryClient.invalidateQueries({ queryKey: KEY });
  const subscribe = useMutation({
    mutationFn: () => api.subscribe({ pack, node, adopt_defaults: adopt }),
    onSuccess: (result) => {
      refresh();
      if (result.draft) router.push(`/config/drafts/${encodeURIComponent(result.draft.id)}`);
    },
  });
  const unsubscribe = useMutation({
    mutationFn: (sub: PackSubscription) => api.unsubscribe(sub.id),
    onSuccess: (result) => {
      setEnding(null);
      refresh();
      if (result.draft) router.push(`/config/drafts/${encodeURIComponent(result.draft.id)}`);
      else setStatus(`${result.subscription.pack}: the subscription ended.`);
    },
  });
  const propose = useMutation({
    mutationFn: () => api.proposePackUpdates(),
    onSuccess: (result) => {
      setStatus(proposalSummary(result.proposals));
      refresh();
    },
  });

  const choices = subscribablePacks(packs, data.subscriptions);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pack && node) subscribe.mutate();
  };
  const failure = subscribe.error ?? propose.error ?? error;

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

      {data.subscriptions.length ? (
        <TableFrame label="Pack subscriptions">
          <thead>
            <tr>
              <th className={th}>Pack</th>
              <th className={th}>Node</th>
              <th className={th}>Version</th>
              <th className={th}>Status</th>
              <th className={th}>
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {data.subscriptions.map((sub) => {
              const link = draftLink(sub);
              return (
                <tr key={sub.id}>
                  <td className={td}>
                    <span className="font-medium">{sub.name ?? sub.pack}</span>
                    <span className="block text-xs text-fg-subtle">
                      <Mono>{sub.pack}</Mono>
                      {sub.publisher && !sub.from_partner ? ` · ${sub.publisher}` : null}
                    </span>
                    {sub.from_partner ? (
                      <Badge
                        tone="neutral"
                        title="Your partner publishes this pack; you can unsubscribe like from any pack"
                      >
                        from {sub.from_partner.name}
                      </Badge>
                    ) : null}
                  </td>
                  <td className={td}>
                    <Mono>{sub.node}</Mono>
                  </td>
                  <td className={td}>
                    <Mono>{sub.version}</Mono>
                    {sub.latest && sub.latest !== sub.version ? (
                      <span className="block text-xs text-fg-subtle">latest {sub.latest}</span>
                    ) : null}
                  </td>
                  <td className={td}>
                    <Badge tone={sub.warning ? "err" : STATUS_TONE[sub.status]}>{sub.status}</Badge>
                    <span className="block text-xs text-fg-muted">{statusText(sub)}</span>
                    {sub.warning ? <span className="block text-xs text-err">{sub.warning}</span> : null}
                  </td>
                  <td className={`${td} whitespace-nowrap text-right`}>
                    {link ? (
                      <Link
                        href={`/config/drafts/${encodeURIComponent(link.id)}`}
                        className="text-sm font-medium hover:underline"
                      >
                        {link.label}
                      </Link>
                    ) : null}
                    {canEdit && (sub.status === "active" || sub.status === "pending") ? (
                      <button
                        type="button"
                        className={`${secondaryButtonClass} ml-2`}
                        onClick={() => setEnding(sub)}
                      >
                        Unsubscribe
                      </button>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </TableFrame>
      ) : (
        <EmptyState title="No packs yet">
          Subscribe a node to a library pack: its standards, skills and guardrails come in through a draft you
          review first.
        </EmptyState>
      )}
      {data.untracked.length ? (
        <p className="mt-2 text-xs text-fg-muted">
          In the config without a subscription: <Mono>{data.untracked.join(", ")}</Mono>
        </p>
      ) : null}

      {canEdit ? (
        <>
          <form onSubmit={submit} className="mt-4 grid gap-3 sm:grid-cols-[1fr_1fr_auto]">
            <div>
              <label htmlFor="subscribe-pack" className={labelClass}>
                Pack
              </label>
              <select
                id="subscribe-pack"
                value={pack}
                onChange={(e) => setPack(e.target.value)}
                className={inputClass}
              >
                <option value="">Choose a pack</option>
                {choices.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} {p.latest} ({sourceLabel(p)})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="subscribe-node" className={labelClass}>
                On node
              </label>
              <NodePicker
                id="subscribe-node"
                nodes={nodes}
                value={node}
                onChange={setNode}
                placeholder="Choose a node"
              />
            </div>
            <div className="flex items-end">
              <button type="submit" className={buttonClass} disabled={!pack || !node || subscribe.isPending}>
                Subscribe
              </button>
            </div>
            <label className="flex items-center gap-2 text-sm sm:col-span-3">
              <input type="checkbox" checked={adopt} onChange={(e) => setAdopt(e.target.checked)} />
              Also take the pack&apos;s default settings and modes (for settings the node does not set yet)
            </label>
          </form>
          <p className="mt-2 text-xs text-fg-muted">
            Subscribing makes a draft with the pack under <Mono>packs/</Mono> and its assets in the
            node&apos;s settings; nothing changes until you publish it. To look inside a pack, pick a version,
            preview what changes or fill in its MCP templates, add it from the{" "}
            <Link href="/catalogue/library" className="underline">
              Library
            </Link>
            .
          </p>
          <div className="mt-3">
            <button
              type="button"
              className={secondaryButtonClass}
              disabled={propose.isPending || !data.subscriptions.length}
              onClick={() => propose.mutate()}
            >
              Look for updates
            </button>
          </div>
        </>
      ) : null}

      <Dialog
        open={ending !== null}
        onClose={() => setEnding(null)}
        title={ending ? `Unsubscribe from ${ending.pack}?` : ""}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setEnding(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={dangerButtonClass}
              disabled={unsubscribe.isPending}
              onClick={() => ending && unsubscribe.mutate(ending)}
            >
              Unsubscribe
            </button>
          </>
        }
      >
        <p>
          {ending?.status === "pending"
            ? "The subscription ends now and its draft is discarded."
            : "A draft removes the pack's files and its assets from the node's settings; it is live once you publish it."}
        </p>
        {unsubscribe.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(unsubscribe.error)}
          </p>
        ) : null}
      </Dialog>
    </>
  );
}
