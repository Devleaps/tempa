"use client";

import { useState } from "react";
import { EXPORT_CONTENTS } from "@/lib/operator";
import { Dialog } from "./dialog";
import { buttonClass, secondaryButtonClass } from "./ui";

const small = `${secondaryButtonClass} h-8 px-3 text-xs`;

/**
 * Export, behind a confirmation that names what the file holds (TEMPA-282): the button only opens the
 * dialog; the download (a form post to `action`, streamed by this app's server) starts from the dialog.
 */
export function ExportButton({ action, subject }: { action: string; subject: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={small}
        onClick={() => setOpen(true)}
        aria-label={`Export all data of ${subject}`}
      >
        Export
      </button>
      <ExportDialog open={open} onClose={() => setOpen(false)} action={action} subject={subject} />
    </>
  );
}

/** The confirmation itself; the form that downloads exists only while it is open. */
export function ExportDialog({
  open,
  onClose,
  action,
  subject,
}: {
  open: boolean;
  onClose: () => void;
  action: string;
  subject: string;
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`Export all data of ${subject}?`}
      description="One JSON file downloads to this device. Keep it as safe as the tenant's data itself; the export is recorded in the audit log."
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={onClose}>
            Cancel
          </button>
          <form method="post" action={action} onSubmit={() => setTimeout(onClose, 0)}>
            <button type="submit" className={buttonClass}>
              Download the export
            </button>
          </form>
        </>
      }
    >
      <p>{EXPORT_CONTENTS}</p>
    </Dialog>
  );
}
