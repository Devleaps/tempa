import { ArrowRight } from "lucide-react";
import Link from "next/link";
import type { Action } from "@/lib/home";
import { WHY_HUB, WHY_PAGES, type Comparison, type Section, type WhyPage } from "@/lib/positioning";
import { PRICING_PUBLIC } from "@/lib/product";
import { ActionLink } from "./public-shell";

/** The positioning pages under /why (TEMPA-103), rendered from `lib/positioning.ts`. */

function ComparisonTable({ comparison }: { comparison: Comparison }) {
  return (
    <div className="mt-10 overflow-x-auto rounded-lg border border-line bg-bg-elev">
      <table className="w-full min-w-[36rem] border-collapse text-left text-sm">
        <caption className="px-5 pt-4 text-left font-medium text-fg">{comparison.caption}</caption>
        <thead>
          <tr>
            {comparison.columns.map((column, index) => (
              <th
                key={column || index}
                scope="col"
                className="border-b border-line px-5 py-3 text-xs font-medium text-fg-muted"
              >
                {column || <span className="sr-only">Topic</span>}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {comparison.rows.map(([topic, ...cells]) => (
            <tr key={topic} className="border-b border-line last:border-b-0">
              <th scope="row" className="px-5 py-3 align-top font-medium text-fg">
                {topic}
              </th>
              {cells.map((cell, index) => (
                <td key={index} className="px-5 py-3 align-top text-fg-muted last:text-fg">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SectionView({ section }: { section: Section }) {
  return (
    <section aria-labelledby={section.id} className="mt-12">
      <h2 id={section.id} className="font-display text-xl font-semibold text-fg">
        {section.heading}
      </h2>
      {section.paragraphs?.map((paragraph) => (
        <p key={paragraph.slice(0, 40)} className="mt-3 max-w-3xl text-fg-muted">
          {paragraph}
        </p>
      ))}
      {section.points ? (
        <ul className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
          {section.points.map((point) => (
            <li key={point.title} className="rounded-lg border border-line bg-bg-elev p-5">
              <h3 className="font-medium text-fg">{point.title}</h3>
              <p className="mt-1 text-sm text-fg-muted">{point.body}</p>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

function MorePages({ current, pages }: { current: string; pages: readonly WhyPage[] }) {
  const others = pages.filter((page) => page.slug !== current);
  return (
    <nav aria-labelledby="more" className="mt-14">
      <h2 id="more" className="font-display text-xl font-semibold text-fg">
        {current ? "Read on" : "Find out more"}
      </h2>
      <ul className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {current ? (
          <li>
            <PageLink href="/why" label={WHY_HUB.label} title={WHY_HUB.title} />
          </li>
        ) : null}
        {others.map((page) => (
          <li key={page.slug}>
            <PageLink href={`/why/${page.slug}`} label={page.label} title={page.title} />
          </li>
        ))}
      </ul>
    </nav>
  );
}

function PageLink({ href, label, title }: { href: string; label: string; title: string }) {
  return (
    <Link
      href={href}
      className="group flex h-full flex-col rounded-lg border border-line bg-bg-elev px-4 py-3 transition-colors hover:border-line-strong"
    >
      <span className="flex items-center justify-between text-sm font-medium text-fg">
        {label}
        <ArrowRight
          className="size-4 text-fg-subtle transition-transform group-hover:translate-x-0.5"
          aria-hidden
        />
      </span>
      <span className="mt-0.5 text-xs text-fg-muted">{title}</span>
    </Link>
  );
}

/** `pages`: every positioning page this build serves (`whyPages()`, the modules' too), for "Read on". */
export function PositioningView({
  page,
  action,
  pages = WHY_PAGES,
}: {
  page: WhyPage;
  action: Action;
  pages?: readonly WhyPage[];
}) {
  return (
    <article className="mx-auto w-full max-w-6xl px-4 py-12 md:py-16">
      <p className="tempa-eyebrow">{page.slug ? page.label : "Why Tempa"}</p>
      <h1 className="mt-2 max-w-3xl font-display text-3xl font-semibold text-fg md:text-4xl">{page.title}</h1>
      <p className="mt-4 max-w-3xl text-lg text-fg-muted">{page.lead}</p>
      {page.comparison ? <ComparisonTable comparison={page.comparison} /> : null}
      {page.sections.map((section) => (
        <SectionView key={section.id} section={section} />
      ))}
      <div className="mt-12 flex flex-wrap items-center gap-3 rounded-lg border border-line bg-bg-elev px-5 py-4">
        <p className="mr-auto text-fg">See what it does for your team.</p>
        <ActionLink action={action} />
        {PRICING_PUBLIC ? (
          <Link href="/pricing" className="text-sm text-fg underline underline-offset-2">
            Pricing
          </Link>
        ) : null}
      </div>
      <MorePages current={page.slug} pages={pages} />
    </article>
  );
}
