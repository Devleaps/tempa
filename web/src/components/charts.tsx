/**
 * Small, quiet visuals for the dashboard. Every chart has a table beside it with the same numbers (the table
 * is the accessible view), so the marks are decorative to screen readers and carry tooltips for the mouse.
 * Colours are fixed categorical slots (globals.css), assigned per entity, never by rank.
 */
import { formatNumber, formatPercent } from "@/lib/format";
import { decisionSlot } from "@/lib/kpi";

/** A single-series rate bar: the filled part is the rate, the track is the whole. */
export function Meter({ rate, label }: { rate: number | null; label: string }) {
  const pct = rate === null ? 0 : Math.max(0, Math.min(1, rate)) * 100;
  return (
    <div className="flex items-center gap-2" title={`${label}: ${formatPercent(rate)}`}>
      <div aria-hidden className="h-2 w-24 shrink-0 overflow-hidden rounded-full bg-bg-inset">
        <div className="h-full rounded-full bg-series-1" style={{ width: `${pct}%` }} />
      </div>
      <span className="tempa-num w-10 text-right text-sm">{formatPercent(rate)}</span>
    </div>
  );
}

/** Columns over time (one series), the latest value labelled directly. */
export function ColumnChart({
  points,
  unit,
  title,
}: {
  points: { label: string; value: number; hint: string }[];
  unit: string;
  title: string;
}) {
  const max = Math.max(1, ...points.map((p) => p.value));
  const last = points[points.length - 1];
  return (
    <figure className="m-0">
      <div aria-hidden className="relative flex h-36 items-end gap-[2px] border-b border-viz-axis">
        <div className="pointer-events-none absolute inset-x-0 top-0 border-t border-dashed border-viz-grid" />
        {points.map((p) => (
          <div key={p.label} className="group relative flex h-full flex-1 items-end" title={p.hint}>
            <div
              className="w-full rounded-t-[4px] bg-series-1 transition-opacity group-hover:opacity-80"
              style={{ height: `${(p.value / max) * 100}%`, minHeight: p.value > 0 ? 2 : 0 }}
            />
          </div>
        ))}
        <span className="absolute -top-0.5 right-0 -translate-y-full text-[11px] text-fg-subtle tempa-num">
          max {formatNumber(max)} {unit}
        </span>
      </div>
      <div aria-hidden className="mt-1 flex justify-between text-[11px] text-fg-subtle">
        <span>{points[0]?.label}</span>
        <span>{last?.label}</span>
      </div>
      <figcaption className="sr-only">{title}. The table below has the numbers.</figcaption>
    </figure>
  );
}

export function SeriesSwatch({ slot }: { slot: number }) {
  return (
    <span
      aria-hidden
      className="inline-block size-2.5 shrink-0 rounded-sm"
      style={{ background: `var(--series-${slot})` }}
    />
  );
}

export function DecisionLegend({ decisions }: { decisions: string[] }) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-muted" aria-label="Legend">
      {decisions.map((d) => (
        <li key={d} className="flex items-center gap-1.5">
          <SeriesSwatch slot={decisionSlot(d)} />
          {d}
        </li>
      ))}
    </ul>
  );
}

/** Horizontal stacked bars, one per policy, segmented by decision, scaled to the largest policy. */
export function StackedBars({
  rows,
  title,
}: {
  rows: { label: string; total: number; parts: { key: string; value: number }[] }[];
  title: string;
}) {
  const max = Math.max(1, ...rows.map((r) => r.total));
  return (
    <figure className="m-0">
      <ul aria-hidden className="flex flex-col gap-2">
        {rows.map((r) => (
          <li key={r.label} className="grid grid-cols-[minmax(6rem,10rem)_1fr_auto] items-center gap-3">
            <span className="truncate font-mono text-xs text-fg" title={r.label}>
              {r.label}
            </span>
            <div className="flex h-3 gap-[2px]" style={{ width: `${(r.total / max) * 100}%` }}>
              {r.parts.map((p, i) => (
                <div
                  key={p.key}
                  title={`${r.label} · ${p.key}: ${formatNumber(p.value)}`}
                  className={i === r.parts.length - 1 ? "rounded-r-[4px]" : ""}
                  style={{
                    flexGrow: p.value,
                    flexBasis: 0,
                    minWidth: 2,
                    background: `var(--series-${decisionSlot(p.key)})`,
                  }}
                />
              ))}
            </div>
            <span className="tempa-num text-xs text-fg-muted">{formatNumber(r.total)}</span>
          </li>
        ))}
      </ul>
      <figcaption className="sr-only">{title}. The table below has the numbers.</figcaption>
    </figure>
  );
}
