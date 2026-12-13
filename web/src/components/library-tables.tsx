import Link from "next/link";
import type {
  LibraryAsset,
  LibraryAssets,
  LibraryFile,
  LibraryMcpTemplate,
  LibraryPackSummary,
  LibraryPackVersion,
  PackSubscription,
  SubscriptionPreview,
} from "@/lib/api-types";
import {
  KINDS,
  contentSummary,
  fillUrl,
  kindsOf,
  previewFormat,
  previewRows,
  publisherLabel,
  settingText,
  splitFrontmatter,
  type McpValues,
} from "@/lib/library";
import { STATUS_TONE, draftLink, statusText } from "@/lib/subscriptions";
import { MarkdownPreview } from "./asset-tables";
import { Badge, EmptyState, Mono, TableFrame, cn, inputClass, labelClass, td, th } from "./ui";

const KIND_LABEL = Object.fromEntries(KINDS.map((k) => [k.key, k.label]));

/** Where a pack comes from, as a badge: the installation, the tenant's partner, or the tenant's own. */
export function PublisherBadge({ pack, tenant }: { pack: LibraryPackSummary; tenant: string }) {
  const label = publisherLabel(pack, tenant);
  const title = pack.from_partner
    ? "Your partner publishes this pack; you can unsubscribe like from any pack"
    : pack.publisher === "tempa"
      ? "Published by this Tempa installation"
      : undefined;
  return (
    <span className="inline-flex flex-wrap gap-1">
      <Badge tone={pack.publisher === "tempa" ? "neutral" : "strong"} title={title}>
        {label}
      </Badge>
      {pack.visibility === "private" ? <Badge tone="warn">private</Badge> : null}
    </span>
  );
}

/** A pack's subscription in one badge: its status and pin. */
export function SubscribedBadge({ sub }: { sub: PackSubscription }) {
  return (
    <Badge tone={sub.warning ? "err" : STATUS_TONE[sub.status]} title={statusText(sub)}>
      {sub.status === "active" ? "subscribed" : sub.status} {sub.version} on {sub.node}
    </Badge>
  );
}

/** The catalogue: one card per pack with what it holds, who publishes it and whether the tenant has it. */
export function PackGrid({
  packs,
  subscriptions,
  tenant,
  onOpen,
}: {
  packs: LibraryPackSummary[];
  /** The tenant's current subscriptions by pack id. */
  subscriptions: Record<string, PackSubscription>;
  tenant: string;
  onOpen: (pack: LibraryPackSummary) => void;
}) {
  if (!packs.length) {
    return <EmptyState title="No packs match">Clear the search or the filters to see every pack.</EmptyState>;
  }
  return (
    <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" aria-label="Library packs">
      {packs.map((pack) => {
        const sub = subscriptions[pack.id];
        return (
          <li key={pack.id} className="flex min-w-0 flex-col rounded-lg border border-line bg-bg-elev p-4">
            <div className="flex min-w-0 items-start justify-between gap-2">
              <h3 className="min-w-0 font-display text-base font-semibold">
                <button
                  type="button"
                  className="text-left hover:underline"
                  onClick={() => onOpen(pack)}
                  aria-label={`Open ${pack.name}`}
                >
                  {pack.name}
                </button>
              </h3>
              <Mono className="shrink-0 text-fg-muted">{pack.latest ?? "no installable version"}</Mono>
            </div>
            <p className="mt-0.5 text-xs text-fg-subtle">
              <Mono>{pack.id}</Mono>
            </p>
            <p className="mt-2 line-clamp-3 text-sm text-fg-muted">{pack.description}</p>
            <div className="mt-3 flex flex-wrap gap-1">
              <PublisherBadge pack={pack} tenant={tenant} />
              {sub ? <SubscribedBadge sub={sub} /> : null}
            </div>
            <ul className="mt-3 flex flex-wrap gap-1" aria-label={`What ${pack.name} holds`}>
              {kindsOf(pack.contents).map((kind) => (
                <li key={kind} className="rounded bg-bg-inset px-1.5 py-0.5 text-[11px] text-fg-muted">
                  {pack.contents?.[kind]?.length} {KIND_LABEL[kind]?.toLowerCase()}
                </li>
              ))}
            </ul>
            <span className="sr-only">{contentSummary(pack.contents)}</span>
          </li>
        );
      })}
    </ul>
  );
}

/** A pack's versions, newest first, with their changes; a yanked version is marked with the reason. */
export function VersionList({
  pack,
  selected,
  onSelect,
}: {
  pack: LibraryPackSummary;
  /** The version whose contents are shown. */
  selected: string;
  onSelect: (version: string) => void;
}) {
  return (
    <ol className="flex flex-col gap-2" aria-label={`Versions of ${pack.name}`}>
      {pack.versions.map((v) => (
        <li key={v.version} className="rounded-md border border-line px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <Mono className="font-medium">{v.version}</Mono>
            {v.version === pack.latest ? <Badge tone="ok">latest</Badge> : null}
            {v.yanked ? <Badge tone="err">yanked</Badge> : null}
            {v.published_at ? (
              <span className="text-xs text-fg-subtle">{v.published_at.slice(0, 10)}</span>
            ) : null}
            <button
              type="button"
              className="ml-auto text-xs underline disabled:no-underline disabled:opacity-60"
              disabled={selected === v.version}
              aria-pressed={selected === v.version}
              onClick={() => onSelect(v.version)}
              aria-label={`Show the contents of ${v.version}`}
            >
              {selected === v.version ? "Shown" : "Show"}
            </button>
          </div>
          {v.yanked ? (
            <p className="mt-1 text-xs text-err">Yanked: {v.yanked.reason}. Not installable.</p>
          ) : null}
          {v.changes.length ? (
            <ul className="mt-1 list-disc pl-5 text-xs text-fg-muted">
              {v.changes.map((change, i) => (
                <li key={i}>{change}</li>
              ))}
            </ul>
          ) : null}
        </li>
      ))}
    </ol>
  );
}

function AssetRow({
  asset,
  selected,
  onPreview,
}: {
  asset: LibraryAsset;
  selected: string | null;
  onPreview: (path: string) => void;
}) {
  const template = "placeholders" in asset ? (asset as LibraryMcpTemplate) : null;
  return (
    <li className="py-1.5">
      <div className="flex flex-wrap items-baseline gap-2">
        <Mono className="font-medium">{asset.name}</Mono>
        {asset.description ? <span className="text-xs text-fg-muted">{asset.description}</span> : null}
      </div>
      {template?.url ? (
        <p className="text-xs text-fg-subtle">
          <Mono>{template.url}</Mono>
          {template.placeholders.length
            ? ` · fill in: ${template.placeholders.map((p) => p.name).join(", ")}`
            : ""}
          {template.credential ? " · needs a credential" : ""}
        </p>
      ) : null}
      <ul className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5">
        {asset.files.map((path) => (
          <li key={path}>
            <button
              type="button"
              onClick={() => onPreview(path)}
              aria-pressed={selected === path}
              aria-label={`Preview ${path}`}
              className={cn(
                "text-xs underline-offset-2 hover:underline",
                selected === path && "font-semibold",
              )}
            >
              <Mono>{path}</Mono>
            </button>
          </li>
        ))}
      </ul>
    </li>
  );
}

/** A version's contents per kind, each file one click from its read-only preview. */
export function AssetList({
  assets,
  selected,
  onPreview,
}: {
  assets: LibraryAssets["assets"];
  selected: string | null;
  onPreview: (path: string) => void;
}) {
  const kinds = KINDS.filter((k) => assets[k.key]?.length);
  if (!kinds.length) return <p className="text-sm text-fg-muted">This version holds no assets.</p>;
  return (
    <div className="flex flex-col gap-3">
      {kinds.map((kind) => (
        <section key={kind.key} aria-labelledby={`library-kind-${kind.key}`}>
          <h4 id={`library-kind-${kind.key}`} className="text-sm font-semibold">
            {kind.label} <span className="font-normal text-fg-subtle">({assets[kind.key].length})</span>
          </h4>
          <ul className="divide-y divide-line">
            {assets[kind.key].map((asset) => (
              <AssetRow key={asset.name} asset={asset} selected={selected} onPreview={onPreview} />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

/** One file, read-only: Markdown rendered as elements (never as HTML), anything else as monospace. */
export function FilePreview({ file }: { file: LibraryFile }) {
  if (file.binary || file.content === null) {
    return (
      <p className="text-sm text-fg-muted">
        {file.path} is not a text file ({file.size} bytes).
      </p>
    );
  }
  const code = (
    <pre className="max-h-96 overflow-auto rounded-md border border-line bg-bg-inset p-3 font-mono text-xs">
      {file.content}
    </pre>
  );
  if (previewFormat(file.path) !== "markdown") return code;
  const { frontmatter, body } = splitFrontmatter(file.content);
  return (
    <div className="flex flex-col gap-2">
      {frontmatter ? (
        <pre className="overflow-x-auto rounded-md border border-line bg-bg-inset p-2 font-mono text-xs text-fg-muted">
          {frontmatter}
        </pre>
      ) : null}
      <div className="max-h-96 overflow-auto rounded-md border border-line p-3">
        <MarkdownPreview source={body} />
      </div>
    </div>
  );
}

/** The default settings a pack suggests, as a node.yaml would hold them. */
export function DefaultsList({ version }: { version: LibraryPackVersion }) {
  const settings = Object.entries(version.defaults?.settings ?? {});
  if (!settings.length) return <p className="text-sm text-fg-muted">This version suggests no settings.</p>;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
      {settings.map(([key, value]) => (
        <div key={key} className="contents">
          <dt className="text-fg-muted">{key}</dt>
          <dd className="min-w-0 break-words">
            <Mono>{settingText(value)}</Mono>
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** The tenant's subscription to a pack: pin, node, status, the draft to review, and its actions. */
export function SubscriptionSummary({
  sub,
  canEdit,
  onUnsubscribe,
  onPropose,
}: {
  sub: PackSubscription;
  canEdit: boolean;
  onUnsubscribe?: () => void;
  onPropose?: () => void;
}) {
  const link = draftLink(sub);
  return (
    <div className="rounded-md border border-line px-3 py-2 text-sm">
      <p className="flex flex-wrap items-center gap-2">
        <Badge tone={sub.warning ? "err" : STATUS_TONE[sub.status]}>{sub.status}</Badge>
        <span>
          Pinned to <Mono>{sub.version}</Mono> on <Mono>{sub.node}</Mono>
        </span>
        {sub.proposals ? null : <span className="text-xs text-fg-subtle">update proposals off</span>}
      </p>
      <p className="mt-1 text-xs text-fg-muted">{statusText(sub)}</p>
      {sub.warning ? <p className="mt-1 text-xs text-err">{sub.warning}</p> : null}
      <div className="mt-2 flex flex-wrap items-center gap-3">
        {link ? (
          <Link
            href={`/config/drafts/${encodeURIComponent(link.id)}`}
            className="text-sm font-medium hover:underline"
          >
            {link.label}
          </Link>
        ) : null}
        {canEdit && onPropose && sub.status === "active" && sub.update_available && !sub.proposal ? (
          <button type="button" className="text-sm underline" onClick={onPropose}>
            Propose {sub.latest} now
          </button>
        ) : null}
        {canEdit && onUnsubscribe && (sub.status === "active" || sub.status === "pending") ? (
          <button type="button" className="text-sm text-err underline" onClick={onUnsubscribe}>
            Unsubscribe
          </button>
        ) : null}
      </div>
    </div>
  );
}

/** The values of a pack's MCP templates: one group per template, every placeholder it declares. */
export function McpValuesFields({
  templates,
  values,
  errors,
  needed,
  onChange,
}: {
  templates: LibraryMcpTemplate[];
  values: McpValues;
  errors: Record<string, string>;
  /** Templates the adopted default settings use: their values are required. */
  needed: string[];
  onChange: (template: string, placeholder: string, value: string) => void;
}) {
  if (!templates.length) return null;
  return (
    <div className="flex flex-col gap-3">
      {templates.map((t) => {
        const required = needed.includes(t.name);
        return (
          <fieldset key={t.name} className="rounded-md border border-line p-3">
            <legend className="px-1 text-sm font-semibold">
              MCP template <Mono>{t.name}</Mono>{" "}
              <span className="font-normal text-fg-muted">
                {required ? "(required: the default settings use it)" : "(optional)"}
              </span>
            </legend>
            {t.description ? <p className="text-xs text-fg-muted">{t.description}</p> : null}
            {t.url ? (
              <p className="mt-1 break-all text-xs">
                URL: <Mono>{fillUrl(t.url, values[t.name] ?? {})}</Mono>
              </p>
            ) : null}
            {required ? null : (
              <p className="mt-1 text-xs text-fg-subtle">
                Leave it empty to leave the endpoint out; fill in every field to add it.
              </p>
            )}
            <div className="mt-2 grid gap-2 sm:grid-cols-2">
              {t.placeholders.map((p) => {
                const id = `mcp-${t.name}-${p.name}`;
                const error = errors[`${t.name}.${p.name}`];
                return (
                  <div key={p.name}>
                    <label htmlFor={id} className={labelClass}>
                      {p.description} (<Mono>{p.name}</Mono>)
                    </label>
                    <input
                      id={id}
                      className={inputClass}
                      value={values[t.name]?.[p.name] ?? ""}
                      placeholder={p.example ?? undefined}
                      aria-invalid={error ? true : undefined}
                      aria-describedby={error ? `${id}-error` : undefined}
                      autoComplete="off"
                      spellCheck={false}
                      onChange={(e) => onChange(t.name, p.name, e.target.value)}
                    />
                    {error ? (
                      <p id={`${id}-error`} className="mt-1 text-xs text-err">
                        {error}
                      </p>
                    ) : null}
                  </div>
                );
              })}
            </div>
            {t.credential ? (
              <p className="mt-2 text-xs text-fg-muted">
                It also needs a credential: {t.credential.description} Store it as the tenant secret{" "}
                <Mono>mcp_credential:{t.name}</Mono>.
              </p>
            ) : null}
          </fieldset>
        );
      })}
    </div>
  );
}

/** What subscribing changes: the node's settings before and after, and what is left out. */
export function SubscriptionPreviewView({ preview }: { preview: SubscriptionPreview }) {
  const rows = previewRows(preview);
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs text-fg-muted">
        The draft adds the pack under <Mono>packs/{preview.pack}/</Mono> and changes{" "}
        <Mono>{preview.node_file}</Mono>: {preview.files.changed.length} files to add or change.
      </p>
      {rows.length ? (
        <TableFrame label="Settings the subscription changes">
          <thead>
            <tr>
              <th className={th}>Setting</th>
              <th className={th}>Now</th>
              <th className={th}>After</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key}>
                <td className={td}>
                  <Mono>{row.key}</Mono>
                  {row.note === "adopted" ? (
                    <span className="block text-xs text-fg-subtle">the pack&apos;s default</span>
                  ) : row.note === "kept" ? (
                    <span className="block text-xs text-fg-subtle">the node&apos;s own mode stays</span>
                  ) : null}
                </td>
                <td className={`${td} break-all`}>
                  {row.before ? (
                    <Mono>{row.before}</Mono>
                  ) : (
                    <span className="text-xs text-fg-subtle">not set</span>
                  )}
                </td>
                <td className={`${td} break-all`}>
                  {row.after ? (
                    <Mono>{row.after}</Mono>
                  ) : (
                    <span className="text-xs text-fg-subtle">not set</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
      ) : (
        <p className="text-sm text-fg-muted">The node&apos;s settings stay as they are.</p>
      )}
      {preview.skipped_mcp.length ? (
        <p className="text-xs text-fg-muted">
          Left out without values: <Mono>{preview.skipped_mcp.join(", ")}</Mono>.
        </p>
      ) : null}
    </div>
  );
}
