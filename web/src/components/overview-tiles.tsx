import { ArrowRight } from "lucide-react";
import Link from "next/link";
import type { Tile, TileGroup, TileTone } from "@/lib/overview";
import { cn } from "./ui";

const ACCENT: Record<TileTone, string> = {
  ok: "border-l-ok",
  warn: "border-l-warn",
  err: "border-l-err",
  neutral: "border-l-line",
};

function TileCard({ tile }: { tile: Tile }) {
  return (
    <div
      data-tile={tile.id}
      className={cn("rounded-lg border border-l-4 border-line bg-bg-elev px-4 py-3", ACCENT[tile.tone])}
    >
      <Link href={tile.href} className="group block">
        <span className="flex items-center justify-between text-xs font-medium text-fg-muted group-hover:text-fg">
          {tile.title}
          <ArrowRight className="size-3.5 transition-transform group-hover:translate-x-0.5" aria-hidden />
        </span>
        <span className="mt-1 block font-display text-2xl font-semibold tempa-num text-fg">{tile.value}</span>
      </Link>
      <p className="mt-1 text-xs text-fg-muted">{tile.note}</p>
      {tile.links?.length ? (
        <ul className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs">
          {tile.links.map((l) => (
            <li key={l.href}>
              <Link href={l.href} className="text-fg underline-offset-2 hover:underline">
                {l.label}
              </Link>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** What needs the viewer's attention, per role (TEMPA-276): each tile opens the page whose rows it counts. */
export function OverviewTiles({ groups }: { groups: TileGroup[] }) {
  if (!groups.length) return null;
  return (
    <div className="mb-6 flex flex-col gap-4">
      {groups.map((g) => (
        <section key={g.id} aria-labelledby={`tiles-${g.id}`}>
          <h2 id={`tiles-${g.id}`} className="mb-2 text-sm font-semibold text-fg">
            {g.title}
          </h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {g.tiles.map((t) => (
              <TileCard key={t.id} tile={t} />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
