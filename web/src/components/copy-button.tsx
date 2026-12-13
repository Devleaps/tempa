"use client";

import { Check, Copy } from "lucide-react";
import { useEffect, useState } from "react";

type CopyState = "idle" | "copied" | "failed";

/**
 * Put `text` on the clipboard: true when it landed. False without a clipboard (an insecure origin, an old
 * browser) or when the browser refuses, so the button can say so instead of pretending.
 */
export async function copyText(
  text: string,
  clipboard: Pick<Clipboard, "writeText"> | undefined,
): Promise<boolean> {
  if (!clipboard) return false;
  try {
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** What the live region says after a copy, for screen readers. */
export function copyMessage(state: CopyState): string {
  if (state === "copied") return "Copied to the clipboard";
  if (state === "failed") return "Could not copy: select the command and copy it yourself";
  return "";
}

/** A small button that copies one command, with a polite announcement of the result. */
export function CopyButton({ text, label }: { text: string; label: string }) {
  const [state, setState] = useState<CopyState>("idle");

  useEffect(() => {
    if (state === "idle") return;
    const timer = setTimeout(() => setState("idle"), 2000);
    return () => clearTimeout(timer);
  }, [state]);

  return (
    <>
      <button
        type="button"
        onClick={() =>
          void copyText(text, navigator.clipboard).then((ok) => setState(ok ? "copied" : "failed"))
        }
        aria-label={`Copy: ${label}`}
        title="Copy"
        className="flex size-8 shrink-0 items-center justify-center rounded-md text-fg-muted transition-colors hover:bg-bg-inset hover:text-fg focus-visible:outline-2 focus-visible:outline-accent"
      >
        {state === "copied" ? (
          <Check className="size-4 text-ok" aria-hidden strokeWidth={1.75} />
        ) : (
          <Copy className="size-4" aria-hidden strokeWidth={1.75} />
        )}
      </button>
      <span role="status" aria-live="polite" className="sr-only">
        {copyMessage(state)}
      </span>
    </>
  );
}
