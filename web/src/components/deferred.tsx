import { Suspense, use, type ReactNode } from "react";

/** A placeholder while a card's numbers load. */
export function CardLoading({ what }: { what: string }) {
  return (
    <p role="status" className="animate-pulse text-sm text-fg-muted">
      Loading {what}…
    </p>
  );
}

function Settled<T>({ promise, children }: { promise: Promise<T>; children: (value: T) => ReactNode }) {
  return <>{children(use(promise))}</>;
}

/**
 * A part of a page that renders once its promise settles (#674). The page around it streams at once: the
 * header, the filters and the parts whose data is there show while a slow part still shows `fallback`. The
 * promise should not reject: `load` (lib/server-api) turns an API error into a value, so a failing part shows
 * its own error and the rest of the page is untouched.
 */
export function Deferred<T>({
  promise,
  fallback,
  children,
}: {
  promise: Promise<T>;
  fallback: ReactNode;
  children: (value: T) => ReactNode;
}) {
  return (
    <Suspense fallback={fallback}>
      <Settled promise={promise}>{children}</Settled>
    </Suspense>
  );
}
