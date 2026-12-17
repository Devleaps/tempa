import { cn } from "./ui";

/**
 * The Tempa mark and lockup, drawn from the brand files in docs/Tempa-visuals (10-unit bars on a 15-unit
 * grid). Inside the themed UI the mark takes the theme's accent (the official files stay red, white or black);
 * the wordmark takes `currentColor`, so it follows the theme.
 */

/** [x, y, width]; every bar is 10 high. */
type Rect = [number, number, number];

// prettier-ignore
const MARK: Rect[] = [
  [0, 0, 100], [30, 15, 70], [55, 30, 20], [45, 45, 40], [30, 60, 70],
];
// prettier-ignore
const WORDMARK: Rect[] = [
  [135, 0, 60], [155, 15, 20], [155, 30, 20], [155, 45, 20], [155, 60, 20], [215, 0, 50], [215, 15, 20],
  [215, 30, 50], [215, 45, 20], [215, 60, 50], [285, 0, 20], [345, 0, 20], [285, 15, 30], [335, 15, 30],
  [285, 30, 20], [315, 30, 20], [345, 30, 20], [285, 45, 20], [345, 45, 20], [285, 60, 20], [345, 60, 20],
  [385, 0, 50], [385, 15, 20], [425, 15, 20], [385, 30, 20], [425, 30, 20], [385, 45, 50], [385, 60, 20],
  [490, 0, 20], [475, 15, 20], [505, 15, 20], [465, 30, 20], [515, 30, 20], [465, 45, 70], [465, 60, 20],
  [515, 60, 20],
];

function Bars({ rects }: { rects: Rect[] }) {
  return rects.map(([x, y, width]) => <rect key={`${x}-${y}`} x={x} y={y} width={width} height={10} />);
}

/** The mark alone, e.g. for tight spaces. Decorative unless given a label. */
export function TempaMark({ className, label }: { className?: string; label?: string }) {
  return (
    <svg
      viewBox="0 0 100 70"
      className={cn("h-5 w-auto", className)}
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <g fill="var(--accent)">
        <Bars rects={MARK} />
      </g>
    </svg>
  );
}

/** Mark plus wordmark. Labelled "Tempa" for assistive tech. */
export function TempaLockup({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 535 70" className={cn("h-5 w-auto", className)} role="img" aria-label="Tempa">
      <g fill="var(--accent)">
        <Bars rects={MARK} />
      </g>
      <g fill="currentColor">
        <Bars rects={WORDMARK} />
      </g>
    </svg>
  );
}
