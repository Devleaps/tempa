"use client";

import { Printer } from "lucide-react";
import { secondaryButtonClass } from "@/components/ui";

/** Opens the browser's print dialog: print the page, or save it as PDF. Hidden on the printout itself. */
export function PrintButton({ label = "Print or save as PDF" }: { label?: string }) {
  return (
    <button type="button" className={`${secondaryButtonClass} print:hidden`} onClick={() => window.print()}>
      <Printer className="size-4" aria-hidden />
      {label}
    </button>
  );
}
