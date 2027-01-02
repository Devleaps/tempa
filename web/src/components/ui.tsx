import { ExternalLink as ExternalIcon } from "lucide-react";
import type { ReactNode } from "react";

export function cn(...classes: (string | false | null | undefined)[]): string {
  return classes.filter(Boolean).join(" ");
}

export const inputClass =
  "h-10 w-full min-w-0 rounded-md border border-line-strong bg-bg px-3 text-sm text-fg outline-none placeholder:text-fg-faint focus:border-accent";

export const buttonClass =
  "inline-flex h-10 items-center justify-center gap-2 rounded-full bg-accent px-5 text-sm font-semibold text-on-accent transition-[background-color,transform] duration-200 hover:-translate-y-px hover:bg-accent-hover disabled:pointer-events-none disabled:opacity-45";

export const secondaryButtonClass =
  "inline-flex h-10 items-center justify-center gap-2 rounded-full border border-line-strong bg-transparent px-5 text-sm font-semibold text-fg transition-[background-color,transform] duration-200 hover:-translate-y-px hover:bg-bg-inset disabled:pointer-events-none disabled:opacity-45";

/** For actions that take something away (revoke); always behind a confirmation. */
export const dangerButtonClass =
  "inline-flex h-10 items-center justify-center gap-2 rounded-full border border-err/50 bg-transparent px-5 text-sm font-semibold text-err transition-colors duration-200 hover:bg-err/10 disabled:opacity-45";

export const labelClass = "mb-1 block text-xs font-medium text-fg-muted";

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      <div className="min-w-0">
        {eyebrow ? <p className="tempa-eyebrow">{eyebrow}</p> : null}
        <h1 className="mt-2 font-display text-3xl leading-none font-extrabold tracking-[-0.03em] text-balance break-words text-fg">
          {title}
        </h1>
        {description ? <div className="mt-2 max-w-3xl text-sm text-fg-muted">{description}</div> : null}
      </div>
      {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function Card({
  title,
  description,
  actions,
  children,
  className,
  id,
}: {
  title?: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  id?: string;
}) {
  return (
    <section
      id={id}
      aria-labelledby={id && title ? `${id}-title` : undefined}
      className={cn("rounded-lg border border-line bg-bg-elev", className)}
    >
      {title ? (
        <div className="flex flex-wrap items-start justify-between gap-2 border-b border-line px-5 py-4">
          <div className="min-w-0">
            <h2
              id={id ? `${id}-title` : undefined}
              className="font-display text-base font-bold tracking-[-0.01em] text-fg"
            >
              {title}
            </h2>
            {description ? <p className="mt-0.5 text-xs text-fg-muted">{description}</p> : null}
          </div>
          {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
        </div>
      ) : null}
      <div className="p-5">{children}</div>
    </section>
  );
}

type Tone = "neutral" | "ok" | "warn" | "err" | "strong";

const TONES: Record<Tone, string> = {
  neutral: "border-line-strong text-fg-muted",
  ok: "border-ok/40 text-ok",
  warn: "border-warn/40 text-warn",
  err: "border-err/40 text-err",
  strong: "border-accent/60 text-accent",
};

export function Badge({
  tone = "neutral",
  children,
  title,
}: {
  tone?: Tone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-0.5 font-mono text-[10.5px] leading-4",
        TONES[tone],
      )}
    >
      {children}
    </span>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-line-strong px-4 py-8 text-center">
      <p className="text-sm font-medium text-fg">{title}</p>
      {children ? <div className="mx-auto mt-1 max-w-md text-sm text-fg-muted">{children}</div> : null}
    </div>
  );
}

export function ExternalLink({
  href,
  children,
  className,
}: {
  href: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer noopener"
      className={cn(
        "inline-flex items-center gap-1 text-sm text-fg-muted underline-offset-2 hover:text-fg hover:underline",
        className,
      )}
    >
      {children}
      <ExternalIcon className="size-3.5 shrink-0" aria-hidden strokeWidth={1.75} />
      <span className="sr-only">(opens in a new tab)</span>
    </a>
  );
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn("font-mono text-[12.5px]", className)}>{children}</span>;
}

/** A scrollable table frame, so wide tables never push the page sideways on a phone. */
export function TableFrame({ children, label }: { children: ReactNode; label: string }) {
  return (
    // relative: absolutely positioned content (sr-only text) is clipped here instead of widening the page.
    <div className="relative -mx-4 overflow-x-auto px-4" role="region" aria-label={label} tabIndex={0}>
      <table className="w-full min-w-[32rem] border-collapse text-sm">{children}</table>
    </div>
  );
}

export const th = "border-b border-line px-2 py-2 text-left text-xs font-medium text-fg-muted first:pl-0";
export const td = "border-b border-line px-2 py-2 align-top first:pl-0";
