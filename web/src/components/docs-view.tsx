import { BookOpen } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { DOC_GROUPS, docHref, type DocHeading, type ParsedDoc } from "@/lib/docs";
import type { Block, Inline } from "@/lib/markdown";
import { cn } from "./ui";

/**
 * The public docs (TEMPA-104): a doc's blocks as React elements (never raw HTML), the docs navigation and the
 * page's table of contents. Links go through `docHref`: a link to a page that is not public is plain text.
 */

function InlineView({ items }: { items: Inline[] }): ReactNode {
  return items.map((item, i) => {
    switch (item.type) {
      case "text":
        return <span key={i}>{item.text}</span>;
      case "code":
        return (
          <code key={i} className="rounded bg-bg-inset px-1 font-mono text-[0.85em] break-words">
            {item.text}
          </code>
        );
      case "strong":
        return (
          <strong key={i} className="font-semibold text-fg">
            <InlineView items={item.children} />
          </strong>
        );
      case "em":
        return (
          <em key={i}>
            <InlineView items={item.children} />
          </em>
        );
      default: {
        const href = docHref(item.href);
        if (!href) return <InlineView key={i} items={item.children} />;
        const external = /^https?:/i.test(href);
        return (
          <a
            key={i}
            href={href}
            className="text-fg underline underline-offset-2"
            {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
          >
            <InlineView items={item.children} />
          </a>
        );
      }
    }
  });
}

const HEADING_CLASS: Record<number, string> = {
  1: "font-display text-3xl font-semibold text-fg",
  2: "mt-10 font-display text-xl font-semibold text-fg",
  3: "mt-8 text-base font-semibold text-fg",
};

function BlockView({ block, ids }: { block: Block; ids: Map<Block, string> }): ReactNode {
  switch (block.type) {
    case "heading": {
      const level = Math.min(block.level, 6);
      const Tag = `h${level}` as "h1" | "h2" | "h3" | "h4" | "h5" | "h6";
      const id = ids.get(block);
      return (
        <Tag
          id={id}
          className={cn("scroll-mt-20", HEADING_CLASS[level] ?? "mt-6 text-sm font-semibold text-fg")}
        >
          <InlineView items={block.children} />
        </Tag>
      );
    }
    case "paragraph":
      return (
        <p className="mt-4 text-fg-muted">
          <InlineView items={block.children} />
        </p>
      );
    case "list": {
      const items = block.items.map((item, i) => (
        <li key={i} className="mt-1.5">
          {item.task !== null ? (
            <input
              type="checkbox"
              checked={item.task}
              readOnly
              disabled
              aria-label={item.task ? "done" : "to do"}
              className="mr-1 align-middle"
            />
          ) : null}
          <InlineView items={item.children} />
          {item.blocks?.map((inner, j) => (
            <BlockView key={j} block={inner} ids={ids} />
          ))}
        </li>
      ));
      const classes = "mt-4 pl-5 text-fg-muted";
      return block.ordered ? (
        <ol className={`${classes} list-decimal`}>{items}</ol>
      ) : (
        <ul className={`${classes} list-disc`}>{items}</ul>
      );
    }
    case "table":
      return (
        <div
          className="mt-5 overflow-x-auto rounded-lg border border-line"
          tabIndex={0}
          role="region"
          aria-label="Table"
        >
          <table className="w-full border-collapse text-left text-sm">
            <thead className="bg-bg-inset">
              <tr>
                {block.head.map((cell, i) => (
                  <th key={i} scope="col" className="px-3 py-2 align-top text-xs font-medium text-fg-muted">
                    <InlineView items={cell} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, i) => (
                <tr key={i} className="border-t border-line">
                  {row.map((cell, j) => (
                    <td key={j} className="px-3 py-2 align-top text-fg-muted">
                      <InlineView items={cell} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "code":
      return (
        <pre
          tabIndex={0}
          className="mt-4 overflow-x-auto rounded-lg border border-line bg-bg-inset p-3 font-mono text-[12.5px] leading-relaxed text-fg"
        >
          <code>{block.text}</code>
        </pre>
      );
    case "quote":
      return (
        <blockquote className="mt-4 border-l-2 border-line-strong pl-4 text-fg-muted">
          <InlineView items={block.children} />
        </blockquote>
      );
    default:
      return <hr className="mt-8 border-line" />;
  }
}

/** A doc's content; top-level headings take the ids `parseDoc` gave them. */
export function DocContent({ doc }: { doc: ParsedDoc }) {
  const { ids } = doc;
  return (
    <div className="max-w-3xl leading-relaxed">
      {doc.blocks.map((block, i) => (
        <BlockView key={i} block={block} ids={ids} />
      ))}
    </div>
  );
}

function NavGroups({ current }: { current?: string }) {
  return DOC_GROUPS.map((group) => (
    <div key={group.title} className="mb-5">
      <p className="text-xs font-medium text-fg-subtle">{group.title}</p>
      <ul className="mt-2 flex flex-col gap-1.5">
        {group.pages.map((page) => (
          <li key={page.slug}>
            <Link
              href={`/docs/${page.slug}`}
              aria-current={page.slug === current ? "page" : undefined}
              className={cn(
                "text-sm underline-offset-4 hover:underline",
                page.slug === current ? "font-medium text-fg" : "text-fg-muted",
              )}
            >
              {page.title}
            </Link>
          </li>
        ))}
      </ul>
    </div>
  ));
}

/** The docs navigation: a sidebar from `md`, a disclosure above the page below it. */
export function DocsNav({ current }: { current?: string }) {
  return (
    <>
      <details className="mb-6 rounded-lg border border-line bg-bg-elev px-4 py-3 md:hidden">
        <summary className="flex items-center gap-2 text-sm font-medium text-fg">
          <BookOpen className="size-4" aria-hidden />
          Docs menu
        </summary>
        <nav aria-label="Docs" className="mt-4">
          <NavGroups current={current} />
        </nav>
      </details>
      <nav aria-label="Docs" className="hidden md:block">
        <Link href="/docs" className="mb-5 block text-sm font-medium text-fg">
          Documentation
        </Link>
        <NavGroups current={current} />
      </nav>
    </>
  );
}

/** "On this page": the doc's second-level headings, on wide screens. */
export function DocsToc({ headings }: { headings: DocHeading[] }) {
  const sections = headings.filter((h) => h.level === 2);
  if (!sections.length) return null;
  return (
    <nav aria-label="On this page" className="hidden lg:block">
      <p className="text-xs font-medium text-fg-subtle">On this page</p>
      <ul className="mt-2 flex flex-col gap-1.5">
        {sections.map((h) => (
          <li key={h.id}>
            <a
              href={`#${h.id}`}
              className="text-xs text-fg-muted underline-offset-4 hover:text-fg hover:underline"
            >
              {h.text}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

function groupId(title: string): string {
  return `group-${title.toLowerCase().replace(/\s+/g, "-")}`;
}

/** The docs' start page: every public page per group. */
export function DocsIndex() {
  return (
    <div className="max-w-3xl">
      <h1 className="font-display text-3xl font-semibold text-fg">Documentation</h1>
      <p className="mt-3 text-fg-muted">
        How to install Tempa in your coding agents, describe your teams&apos; standards and guardrails as
        config, write policies, and connect company context and your own agents through MCP.
      </p>
      {DOC_GROUPS.map((group) => (
        <section key={group.title} aria-labelledby={groupId(group.title)} className="mt-10">
          <h2 id={groupId(group.title)} className="font-display text-xl font-semibold text-fg">
            {group.title}
          </h2>
          <ul className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
            {group.pages.map((page) => (
              <li key={page.slug}>
                <Link
                  href={`/docs/${page.slug}`}
                  className="flex h-full flex-col rounded-lg border border-line bg-bg-elev px-4 py-3 transition-colors hover:border-line-strong"
                >
                  <span className="text-sm font-medium text-fg">{page.title}</span>
                  <span className="mt-1 text-xs text-fg-muted">{page.summary}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
