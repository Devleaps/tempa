import { BookOpen, Bot, FileText, Plug, Sparkles, Terminal } from "lucide-react";
import type { ReactNode } from "react";
import type { AssetKind, AssetKindInfo, AssetSummary } from "@/lib/api-types";
import { usedByText } from "@/lib/assets";
import { parseMarkdown, type Block, type Inline } from "@/lib/markdown";
import { Badge, Mono, cn, td, th } from "./ui";

const KIND_ICONS: Record<AssetKind, typeof FileText> = {
  standard: BookOpen,
  skill: Sparkles,
  command: Terminal,
  agent: Bot,
  mcp: Plug,
};

export function AssetIcon({ kind }: { kind: AssetKind }) {
  const Icon = KIND_ICONS[kind] ?? FileText;
  return <Icon className="size-4 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.75} />;
}

/**
 * The draft's assets, one section per kind: name, description, who uses it, the library pack it comes from
 * and its issues; the row's button opens the asset's editor.
 */
export function AssetGroups({
  groups,
  selected,
  onOpen,
  onCreate,
  canCreate = () => true,
}: {
  groups: { info: AssetKindInfo; assets: AssetSummary[] }[];
  selected: string | null;
  onOpen: (asset: AssetSummary) => void;
  onCreate?: (kind: AssetKindInfo) => void;
  /** Kinds the viewer may make new assets of (with onCreate); default every kind. */
  canCreate?: (kind: AssetKind) => boolean;
}) {
  return (
    <div className="flex flex-col gap-4">
      {groups.map(({ info, assets }) => (
        <section key={info.kind} aria-labelledby={`assets-${info.kind}`}>
          <div className="mb-1 flex items-center gap-2">
            <AssetIcon kind={info.kind} />
            <h3 id={`assets-${info.kind}`} className="text-sm font-semibold capitalize">
              {info.label}s
            </h3>
            <span className="text-xs text-fg-subtle">
              <Mono>{info.layout}</Mono>
            </span>
            {onCreate && canCreate(info.kind) ? (
              <button
                type="button"
                className="ml-auto text-xs underline"
                onClick={() => onCreate(info)}
                aria-label={`New ${info.label}`}
              >
                New
              </button>
            ) : null}
          </div>
          {assets.length ? (
            <ul className="flex flex-col">
              {assets.map((asset) => {
                const key = `${asset.kind}/${asset.name}/${asset.pack ?? ""}`;
                const errors = asset.issues.filter((i) => i.level !== "warning").length;
                const used = usedByText(asset.used_by);
                return (
                  <li key={key}>
                    <button
                      type="button"
                      onClick={() => onOpen(asset)}
                      aria-current={selected === key ? "true" : undefined}
                      aria-label={`Open ${info.label} ${asset.name}`}
                      className={cn(
                        "flex w-full min-w-0 flex-col rounded px-1 py-1 text-left hover:bg-bg-inset",
                        selected === key && "bg-bg-inset",
                      )}
                    >
                      <span className="flex flex-wrap items-center gap-1.5">
                        <Mono className="text-xs font-medium">{asset.name}</Mono>
                        {asset.pack ? <Badge tone="neutral">pack {asset.pack}</Badge> : null}
                        {errors ? <Badge tone="err">{errors} errors</Badge> : null}
                        {asset.files.length ? (
                          <span className="text-xs text-fg-subtle">+{asset.files.length} files</span>
                        ) : null}
                      </span>
                      {asset.description ? (
                        <span className="truncate text-xs text-fg-muted">{asset.description}</span>
                      ) : null}
                      <span className="text-xs text-fg-subtle">{used ?? "not used by any node"}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="text-xs text-fg-muted">None in this draft.</p>
          )}
        </section>
      ))}
    </div>
  );
}

function InlineView({ items }: { items: Inline[] }) {
  return (
    <>
      {items.map((item, i) => {
        if (item.type === "text") return <span key={i}>{item.text}</span>;
        if (item.type === "code")
          return (
            <code key={i} className="rounded bg-bg-inset px-1 font-mono text-[0.85em]">
              {item.text}
            </code>
          );
        if (item.type === "strong")
          return (
            <strong key={i}>
              <InlineView items={item.children} />
            </strong>
          );
        if (item.type === "em")
          return (
            <em key={i}>
              <InlineView items={item.children} />
            </em>
          );
        return item.href ? (
          <a
            key={i}
            href={item.href}
            target="_blank"
            rel="noopener noreferrer nofollow"
            className="underline"
          >
            <InlineView items={item.children} />
          </a>
        ) : (
          <span key={i} className="underline decoration-dotted">
            <InlineView items={item.children} />
          </span>
        );
      })}
    </>
  );
}

const HEADING_CLASS = ["text-lg font-semibold", "text-base font-semibold", "text-sm font-semibold"];

function BlockView({ block }: { block: Block }): ReactNode {
  switch (block.type) {
    case "heading": {
      const Tag = `h${Math.min(block.level + 2, 6)}` as "h3" | "h4" | "h5" | "h6";
      return (
        <Tag className={HEADING_CLASS[Math.min(block.level, 3) - 1]}>
          <InlineView items={block.children} />
        </Tag>
      );
    }
    case "paragraph":
      return (
        <p>
          <InlineView items={block.children} />
        </p>
      );
    case "list": {
      const items = block.items.map((item, i) => (
        <li key={i}>
          {item.task !== null ? (
            <input type="checkbox" checked={item.task} readOnly disabled className="mr-1 align-middle" />
          ) : null}
          <InlineView items={item.children} />
          {item.blocks?.map((inner, j) => (
            <BlockView key={j} block={inner} />
          ))}
        </li>
      ));
      return block.ordered ? (
        <ol className="list-decimal pl-5">{items}</ol>
      ) : (
        <ul className="list-disc pl-5">{items}</ul>
      );
    }
    case "code":
      return (
        <pre className="overflow-x-auto rounded-md border border-line bg-bg-inset p-2 font-mono text-xs">
          {block.text}
        </pre>
      );
    case "quote":
      return (
        <blockquote className="border-l-2 border-line pl-3 text-fg-muted">
          <InlineView items={block.children} />
        </blockquote>
      );
    case "table":
      return (
        <div className="overflow-x-auto">
          <table className="border-collapse text-xs">
            <thead>
              <tr>
                {block.head.map((cell, i) => (
                  <th key={i} scope="col" className={th}>
                    <InlineView items={cell} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, i) => (
                <tr key={i}>
                  {row.map((cell, j) => (
                    <td key={j} className={td}>
                      <InlineView items={cell} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    default:
      return <hr className="border-line" />;
  }
}

/** The live preview of a Markdown body: rendered as elements from `parseMarkdown`, never as raw HTML. */
export function MarkdownPreview({ source }: { source: string }) {
  const blocks = parseMarkdown(source);
  if (!blocks.length) return <p className="text-sm text-fg-subtle">Nothing to preview yet.</p>;
  return (
    <div className="flex flex-col gap-2 text-sm text-fg">
      {blocks.map((block, i) => (
        <BlockView key={i} block={block} />
      ))}
    </div>
  );
}
