import { formatDuration, stepLabel, stepShares } from "@/lib/work";

/** Time per step as one bar, with the durations under it (the Delivered table and the work item log). */
export function StepBar({ steps }: { steps: { step: string; seconds: number }[] }) {
  const shares = stepShares(steps);
  if (!shares.length) return <span className="text-fg-subtle">—</span>;
  const tones = ["bg-series-1", "bg-series-2", "bg-series-3", "bg-series-4", "bg-series-5"];
  return (
    <div className="min-w-40">
      <div className="flex h-2 overflow-hidden rounded-full bg-bg-inset" aria-hidden>
        {shares.map((s, i) => (
          <span key={s.step} className={tones[i % tones.length]} style={{ width: `${s.share * 100}%` }} />
        ))}
      </div>
      <p className="mt-1 text-xs text-fg-muted">
        {shares.map((s) => `${stepLabel(s.step)} ${formatDuration(s.seconds)}`).join(" · ")}
      </p>
    </div>
  );
}
