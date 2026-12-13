"use client";

import { X } from "lucide-react";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { dangerButtonClass, secondaryButtonClass } from "./ui";

/**
 * A modal dialog on the native <dialog> element: focus is trapped and returned by the browser, Escape and
 * the close button call `onClose`, and the page behind is inert. Content renders only while open.
 */
export function Dialog({
  open,
  onClose,
  title,
  description,
  children,
  actions,
  wide = false,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
  /** Room for a form with several sections (a node of the tree editor); it scrolls when taller. */
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      aria-labelledby={`${id}-title`}
      aria-describedby={description ? `${id}-description` : undefined}
      className={`m-auto ${wide ? "w-[min(52rem,calc(100vw-2rem))]" : "w-[min(34rem,calc(100vw-2rem))]"} max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-lg border border-line bg-bg-elev p-0 text-fg shadow-xl backdrop:bg-black/40`}
    >
      {open ? (
        <>
          <div className="flex items-start justify-between gap-3 border-b border-line px-4 py-3">
            <div className="min-w-0">
              <h2 id={`${id}-title`} className="font-display text-base font-semibold">
                {title}
              </h2>
              {description ? (
                <p id={`${id}-description`} className="mt-0.5 text-xs text-fg-muted">
                  {description}
                </p>
              ) : null}
            </div>
            <button
              type="button"
              onClick={onClose}
              className="rounded-md p-1 text-fg-muted hover:bg-bg-inset hover:text-fg"
              aria-label="Close"
            >
              <X className="size-4" aria-hidden />
            </button>
          </div>
          {children ? <div className="px-4 py-4 text-sm">{children}</div> : null}
          {actions ? (
            <div className="flex flex-wrap justify-end gap-2 border-t border-line px-4 py-3">{actions}</div>
          ) : null}
        </>
      ) : null}
    </dialog>
  );
}

/**
 * The one confirmation for a destructive action (delete, remove, revoke, disconnect): a modal Dialog that
 * says what goes, with Cancel and a danger button that names the action. Nothing happens until the person
 * clicks it; Escape, the close button and Cancel call `onCancel`.
 */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel,
  busy = false,
  disabled = false,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: ReactNode;
  /** What happens, in a sentence or two (and any option, such as "also take it out of the settings"). */
  children?: ReactNode;
  /** The danger button's text: the action, such as "Remove" or "Delete". */
  confirmLabel: string;
  busy?: boolean;
  disabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Dialog
      open={open}
      onClose={onCancel}
      title={title}
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onCancel}>
            Cancel
          </button>
          <button type="button" className={dangerButtonClass} disabled={busy || disabled} onClick={onConfirm}>
            {confirmLabel}
          </button>
        </>
      }
    >
      {children}
    </Dialog>
  );
}
