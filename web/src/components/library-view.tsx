"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type {
  LibraryPackList,
  LibraryPackSummary,
  PackKind,
  PackSubscription,
  SubscriptionList,
} from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  KINDS,
  NO_FILTER,
  checkMcpValues,
  currentSubscription,
  filterPacks,
  publisherOptions,
  versionChoices,
  type LibraryFilter,
  type McpValues,
} from "@/lib/library";
import { proposalSummary } from "@/lib/subscriptions";
import { Dialog } from "./dialog";
import {
  AssetList,
  DefaultsList,
  FilePreview,
  McpValuesFields,
  PackGrid,
  PublisherBadge,
  SubscriptionPreviewView,
  SubscriptionSummary,
  VersionList,
} from "./library-tables";
import { NodePicker, type PickerNode } from "./node-picker";
import { Mono, buttonClass, dangerButtonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const PACKS = ["library", "packs"];
const SUBSCRIPTIONS = ["subscriptions"];

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

function Alert({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <p role="alert" className="rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
      {message(error)}
    </p>
  );
}

/** A value that settles a moment after its last change, so the preview is not asked on every keystroke. */
export function useSettled<T>(value: T, ms = 400): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

/**
 * The starter library (TEMPA-121): the packs the tenant may see as a catalogue with search and filters; a
 * pack's detail (versions, changelog, contents with read-only file previews, suggested settings) in a dialog;
 * and, for the tenant's config editors, adding it to a node through a draft. Everything goes through the API.
 */
export function LibraryView({
  initialPacks,
  initialSubscriptions,
  nodes,
  tenant,
  canEdit,
}: {
  initialPacks: LibraryPackList;
  initialSubscriptions: SubscriptionList;
  nodes: readonly PickerNode[];
  tenant: string;
  canEdit: boolean;
}) {
  const packs = useQuery({ queryKey: PACKS, queryFn: () => api.libraryPacks(), initialData: initialPacks });
  const subs = useQuery({
    queryKey: SUBSCRIPTIONS,
    queryFn: () => api.subscriptions(),
    initialData: initialSubscriptions,
  });
  const [filter, setFilter] = useState<LibraryFilter>(NO_FILTER);
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);

  const all = packs.data.packs;
  const current = subs.data.subscriptions;
  const shown = filterPacks(all, current, filter);
  const byPack = Object.fromEntries(
    all.flatMap((p) => {
      const sub = currentSubscription(p.id, current);
      return sub ? [[p.id, sub] as const] : [];
    }),
  );
  const set = (change: Partial<LibraryFilter>) => setFilter((f) => ({ ...f, ...change }));
  const openPack = all.find((p) => p.id === open) ?? null;
  const addPack = all.find((p) => p.id === adding) ?? null;

  return (
    <>
      <Alert error={packs.error ?? subs.error} />
      <form
        role="search"
        aria-label="Search the library"
        className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-[2fr_1fr_1fr_1fr]"
        onSubmit={(e) => e.preventDefault()}
      >
        <div>
          <label htmlFor="library-q" className={labelClass}>
            Search
          </label>
          <input
            id="library-q"
            type="search"
            className={inputClass}
            placeholder="Name, description or asset"
            value={filter.q}
            onChange={(e) => set({ q: e.target.value })}
          />
        </div>
        <div>
          <label htmlFor="library-publisher" className={labelClass}>
            Publisher
          </label>
          <select
            id="library-publisher"
            className={inputClass}
            value={filter.publisher}
            onChange={(e) => set({ publisher: e.target.value })}
          >
            <option value="">All publishers</option>
            {publisherOptions(all, tenant).map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="library-kind" className={labelClass}>
            Holds
          </label>
          <select
            id="library-kind"
            className={inputClass}
            value={filter.kind}
            onChange={(e) => set({ kind: e.target.value as PackKind | "" })}
          >
            <option value="">Any kind</option>
            {KINDS.map((k) => (
              <option key={k.key} value={k.key}>
                {k.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="library-subscribed" className={labelClass}>
            Subscribed
          </label>
          <select
            id="library-subscribed"
            className={inputClass}
            value={filter.subscribed}
            onChange={(e) => set({ subscribed: e.target.value as LibraryFilter["subscribed"] })}
          >
            <option value="">All packs</option>
            <option value="yes">Subscribed</option>
            <option value="no">Not subscribed</option>
          </select>
        </div>
      </form>
      <p role="status" aria-live="polite" className="mb-2 text-xs text-fg-muted">
        {shown.length} of {all.length} packs
      </p>
      <PackGrid packs={shown} subscriptions={byPack} tenant={tenant} onOpen={(p) => setOpen(p.id)} />

      <PackDialog
        pack={openPack}
        sub={openPack ? (byPack[openPack.id] ?? null) : null}
        tenant={tenant}
        canEdit={canEdit}
        onClose={() => setOpen(null)}
        onAdd={(p) => setAdding(p.id)}
      />
      <SubscribeDialog pack={addPack} nodes={nodes} onClose={() => setAdding(null)} />
    </>
  );
}

/** A pack in full: subscription, versions with changelog, contents and their files, suggested settings. */
function PackDialog({
  pack,
  sub,
  tenant,
  canEdit,
  onClose,
  onAdd,
}: {
  pack: LibraryPackSummary | null;
  sub: PackSubscription | null;
  tenant: string;
  canEdit: boolean;
  onClose: () => void;
  onAdd: (pack: LibraryPackSummary) => void;
}) {
  return (
    <Dialog
      open={pack !== null}
      onClose={onClose}
      wide
      title={pack ? pack.name : ""}
      description={pack ? pack.description : undefined}
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>
            Close
          </button>
          {pack && canEdit && !sub && pack.latest ? (
            <button type="button" className={buttonClass} onClick={() => onAdd(pack)}>
              Add to a node
            </button>
          ) : null}
        </>
      }
    >
      {pack ? <PackDetail key={pack.id} pack={pack} sub={sub} tenant={tenant} canEdit={canEdit} /> : null}
    </Dialog>
  );
}

function PackDetail({
  pack,
  sub,
  tenant,
  canEdit,
}: {
  pack: LibraryPackSummary;
  sub: PackSubscription | null;
  tenant: string;
  canEdit: boolean;
}) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [version, setVersion] = useState(pack.latest ?? pack.versions[0]?.version ?? "latest");
  const [path, setPath] = useState<string | null>(null);
  const [ending, setEnding] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const detail = useQuery({
    queryKey: ["library", pack.id, version],
    queryFn: () => api.libraryVersion(pack.id, version),
  });
  const assets = useQuery({
    queryKey: ["library", pack.id, version, "assets"],
    queryFn: () => api.libraryAssets(pack.id, version),
  });
  const file = useQuery({
    queryKey: ["library", pack.id, version, "file", path],
    queryFn: () => api.libraryFile(pack.id, version, path!),
    enabled: path !== null,
  });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: SUBSCRIPTIONS });
  const unsubscribe = useMutation({
    mutationFn: (s: PackSubscription) => api.unsubscribe(s.id),
    onSuccess: (result) => {
      setEnding(false);
      refresh();
      if (result.draft) router.push(`/config/drafts/${encodeURIComponent(result.draft.id)}`);
      else setStatus(`${result.subscription.pack}: the subscription ended.`);
    },
  });
  const propose = useMutation({
    mutationFn: () => api.proposePackUpdates(pack.id),
    onSuccess: (result) => {
      setStatus(proposalSummary(result.proposals));
      refresh();
    },
  });

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
        <PublisherBadge pack={pack} tenant={tenant} />
        <Mono>{pack.id}</Mono>
      </div>
      {status ? (
        <p role="status" className="rounded-md border border-ok/40 px-3 py-2 text-sm">
          {status}
        </p>
      ) : null}
      <Alert error={unsubscribe.error ?? propose.error} />
      {sub ? (
        <section aria-labelledby="pack-subscription">
          <h3 id="pack-subscription" className="mb-1 text-sm font-semibold">
            Your subscription
          </h3>
          <SubscriptionSummary
            sub={sub}
            canEdit={canEdit}
            onUnsubscribe={() => setEnding(true)}
            onPropose={() => propose.mutate()}
          />
          {ending ? (
            <div
              className="mt-2 rounded-md border border-err/40 p-3 text-sm"
              role="group"
              aria-label="Unsubscribe"
            >
              <p>
                {sub.status === "pending"
                  ? "The subscription ends now and its draft is discarded."
                  : "A draft removes the pack's files and its assets from the node's settings; it is live once you publish it."}
              </p>
              <div className="mt-2 flex gap-2">
                <button type="button" className={secondaryButtonClass} onClick={() => setEnding(false)}>
                  Cancel
                </button>
                <button
                  type="button"
                  className={dangerButtonClass}
                  disabled={unsubscribe.isPending}
                  onClick={() => unsubscribe.mutate(sub)}
                >
                  Unsubscribe
                </button>
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      <section aria-labelledby="pack-versions">
        <h3 id="pack-versions" className="mb-1 text-sm font-semibold">
          Versions
        </h3>
        <VersionList
          pack={pack}
          selected={version}
          onSelect={(v) => {
            setVersion(v);
            setPath(null);
          }}
        />
      </section>

      <section aria-labelledby="pack-contents">
        <h3 id="pack-contents" className="mb-1 text-sm font-semibold">
          Contents of <Mono>{version}</Mono>
        </h3>
        <Alert error={assets.error} />
        {assets.data ? (
          <AssetList assets={assets.data.assets} selected={path} onPreview={setPath} />
        ) : assets.isPending ? (
          <p className="text-sm text-fg-muted">Loading…</p>
        ) : null}
        {path ? (
          <div className="mt-3" aria-live="polite">
            <p className="mb-1 text-xs text-fg-muted">
              <Mono>{path}</Mono> (read-only)
            </p>
            <Alert error={file.error} />
            {file.data ? <FilePreview file={file.data} /> : <p className="text-sm text-fg-muted">Loading…</p>}
          </div>
        ) : null}
      </section>

      <section aria-labelledby="pack-defaults">
        <h3 id="pack-defaults" className="mb-1 text-sm font-semibold">
          Settings it suggests
        </h3>
        <Alert error={detail.error} />
        {detail.data ? <DefaultsList version={detail.data} /> : null}
        <p className="mt-1 text-xs text-fg-subtle">
          Adopted only when you choose to, for settings the node does not set yet.
        </p>
      </section>
    </div>
  );
}

/** Add a pack to a node: node, version, defaults and MCP values, a preview of what changes, then the draft. */
function SubscribeDialog({
  pack,
  nodes,
  onClose,
}: {
  pack: LibraryPackSummary | null;
  nodes: readonly PickerNode[];
  onClose: () => void;
}) {
  return (
    <Dialog
      open={pack !== null}
      onClose={onClose}
      wide
      title={pack ? `Add ${pack.name} to a node` : ""}
      description="Makes a draft you review (diff, preview) and publish; nothing changes before that."
    >
      {pack ? <SubscribeForm key={pack.id} pack={pack} nodes={nodes} onCancel={onClose} /> : null}
    </Dialog>
  );
}

function SubscribeForm({
  pack,
  nodes,
  onCancel,
}: {
  pack: LibraryPackSummary;
  nodes: readonly PickerNode[];
  onCancel: () => void;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [node, setNode] = useState("");
  const [version, setVersion] = useState(pack.latest ? "latest" : "");
  const [adopt, setAdopt] = useState(false);
  const [values, setValues] = useState<McpValues>({});
  const [touched, setTouched] = useState(false);
  const assets = useQuery({
    queryKey: ["library", pack.id, version, "assets"],
    queryFn: () => api.libraryAssets(pack.id, version),
    enabled: version !== "",
  });
  const templates = assets.data?.assets.mcp ?? [];
  const needed = adopt ? (assets.data?.default_mcp ?? []) : [];
  const checked = checkMcpValues(templates, values, needed);
  const valid = Object.keys(checked.errors).length === 0;
  const body = { pack: pack.id, node, version, adopt_defaults: adopt, mcp_values: checked.body };
  // The request as text: a stable value to settle on, rebuilt objects or not.
  const settled = useSettled(JSON.stringify(body));
  const preview = useQuery({
    queryKey: ["library", "preview", settled],
    queryFn: () => api.previewSubscription(JSON.parse(settled) as typeof body),
    enabled: Boolean(node && version) && valid,
    retry: false,
  });
  const subscribe = useMutation({
    mutationFn: () => api.subscribe(body),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: SUBSCRIPTIONS });
      if (result.draft) router.push(`/config/drafts/${encodeURIComponent(result.draft.id)}`);
    },
  });
  const change = (template: string, placeholder: string, value: string) =>
    setValues((v) => ({ ...v, [template]: { ...v[template], [placeholder]: value } }));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setTouched(true);
    if (node && version && valid) subscribe.mutate();
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
      <div>
        <label htmlFor="subscribe-node" className={labelClass}>
          On node
        </label>
        <NodePicker id="subscribe-node" nodes={nodes} value={node} onChange={setNode} />
        {nodes.length ? null : (
          <p className="mt-1 text-sm text-fg-muted">
            No nodes in the live config yet: publish a config first.
          </p>
        )}
      </div>
      {touched && !node ? (
        <p className="text-xs text-err">Choose the node whose settings add the pack.</p>
      ) : null}
      <div>
        <label htmlFor="subscribe-version" className={labelClass}>
          Version
        </label>
        <select
          id="subscribe-version"
          className={inputClass}
          value={version}
          onChange={(e) => setVersion(e.target.value)}
        >
          {versionChoices(pack).map((v) => (
            <option key={v.value} value={v.value}>
              {v.label}
            </option>
          ))}
        </select>
        <p className="mt-1 text-xs text-fg-subtle">
          The draft pins the version it adds; newer ones come in as update proposals you review.
        </p>
      </div>
      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          className="mt-1"
          checked={adopt}
          onChange={(e) => setAdopt(e.target.checked)}
        />
        <span>
          Also take the pack&apos;s default settings and modes, for the settings the node does not set yet
        </span>
      </label>
      <Alert error={assets.error} />
      <McpValuesFields
        templates={templates}
        values={values}
        errors={touched || needed.length ? checked.errors : {}}
        needed={needed}
        onChange={change}
      />

      <section aria-labelledby="subscribe-preview" aria-live="polite">
        <h3 id="subscribe-preview" className="mb-1 text-sm font-semibold">
          What changes
        </h3>
        {!node ? (
          <p className="text-sm text-fg-muted">Choose a node to see what the draft changes.</p>
        ) : !valid ? (
          <p className="text-sm text-fg-muted">Complete the MCP template values to see what changes.</p>
        ) : preview.error ? (
          <Alert error={preview.error} />
        ) : preview.data ? (
          <SubscriptionPreviewView preview={preview.data} />
        ) : (
          <p className="text-sm text-fg-muted">Working it out…</p>
        )}
      </section>

      <Alert error={subscribe.error} />
      <div className="flex flex-wrap justify-end gap-2 border-t border-line pt-3">
        <button type="button" className={secondaryButtonClass} onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className={buttonClass} disabled={subscribe.isPending}>
          Make the draft
        </button>
      </div>
    </form>
  );
}
