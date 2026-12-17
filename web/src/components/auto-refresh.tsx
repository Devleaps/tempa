"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useTransition } from "react";

/** One tick of the timer: refresh only while the page is visible and the previous refresh has finished. */
export function refreshTick(page: {
  visible: () => boolean;
  pending: () => boolean;
  refresh: () => void;
}): () => void {
  return () => {
    if (!page.visible() || page.pending()) return;
    page.refresh();
  };
}

/** Run `tick` every `seconds`; the returned function stops it. */
export function startAutoRefresh(seconds: number, tick: () => void): () => void {
  const id = setInterval(tick, seconds * 1000);
  return () => clearInterval(id);
}

/** Re-render the server page every `seconds` while the tab is visible (the live work board). A refresh never
 * starts while the previous one is still loading, so a slow page is not asked for again and again. It
 * re-renders the same URL, so what the URL holds (the work board's opened lanes, `?more=`) stays. */
export function AutoRefresh({ seconds }: { seconds: number }) {
  const router = useRouter();
  const [isPending, startTransition] = useTransition();
  const pending = useRef(isPending);
  useEffect(() => {
    pending.current = isPending;
  }, [isPending]);
  useEffect(() => {
    const tick = refreshTick({
      visible: () => document.visibilityState === "visible",
      pending: () => pending.current,
      refresh: () => startTransition(() => router.refresh()),
    });
    const stop = startAutoRefresh(seconds, tick);
    document.addEventListener("visibilitychange", tick);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", tick);
    };
  }, [router, seconds]);
  return null;
}
