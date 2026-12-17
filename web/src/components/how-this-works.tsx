"use client";

import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type SyntheticEvent } from "react";
import { browserStore, readCollapsed, writeCollapsed } from "@/lib/collapsed";
import type { Intro } from "@/lib/config-pages";

/**
 * "How this works" at the top of a Config page: what it is, how it works in the tenant's mode, what the viewer
 * can do, and the doc to read more. Open by default; collapsing it is remembered in this browser.
 */
export function HowThisWorks({ id, intro }: { id: string; intro: Intro }) {
  const [open, setOpen] = useState(true);
  useEffect(() => {
    if (readCollapsed(browserStore, id)) setOpen(false);
  }, [id]);
  const toggle = (event: SyntheticEvent<HTMLDetailsElement>) => {
    const now = event.currentTarget.open;
    if (now === open) return;
    setOpen(now);
    writeCollapsed(browserStore, id, !now);
  };
  return (
    <details
      open={open}
      onToggle={toggle}
      className="mb-4 rounded-lg border border-line bg-bg-elev px-5 py-3"
      data-intro={id}
    >
      <summary className="flex cursor-pointer items-center gap-1.5 text-sm font-semibold text-fg">
        <ChevronRight className="tempa-chevron size-4 transition-transform" aria-hidden />
        How this works
      </summary>
      <div className="mt-2 max-w-3xl text-sm text-fg-muted">
        <p>{intro.sentences.join(" ")}</p>
        <p className="mt-2">
          Read more:{" "}
          <Link href={intro.doc.href} className="text-fg underline-offset-2 hover:underline">
            {intro.doc.label}
          </Link>
        </p>
      </div>
    </details>
  );
}
