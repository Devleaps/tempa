import Link from "next/link";
import type { LegendEntry, SubNavLink } from "@/lib/config-pages";
import { Badge, cn } from "./ui";

/**
 * A section's pages as a tab bar (Config, Settings): links in a labelled nav, the current one with
 * `aria-current="page"`. Each tab is a page of its own, so the URL, back button and deep links work.
 */
export function SubNav({
  label,
  links,
  current,
}: {
  label: string;
  links: readonly SubNavLink[];
  current: string | null;
}) {
  return (
    <nav aria-label={label} className="mb-4 overflow-x-auto border-b border-line">
      <ul className="flex min-w-max gap-1">
        {links.map((link) => (
          <li key={link.href}>
            <Link
              href={link.href}
              aria-current={current === link.href ? "page" : undefined}
              className={cn(
                "-mb-px block border-b-2 px-3 py-2 text-sm font-medium",
                current === link.href
                  ? "border-accent text-fg"
                  : "border-transparent text-fg-muted hover:text-fg",
              )}
            >
              {link.label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** What each status badge means, as a compact definition list under a table. */
export function StatusLegend({ label, entries }: { label: string; entries: readonly LegendEntry[] }) {
  return (
    <dl aria-label={label} className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-fg-muted">
      {entries.map((e) => (
        <div key={e.label} className="flex items-center gap-1.5">
          <dt>
            <Badge tone={e.tone}>{e.label}</Badge>
          </dt>
          <dd>{e.meaning}</dd>
        </div>
      ))}
    </dl>
  );
}
