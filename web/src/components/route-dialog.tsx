"use client";

import { useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { Dialog } from "./dialog";

/**
 * A dialog that is open because the URL says so (`?version=<id>`): deep-linkable, rendered by the server page,
 * and closing it (Escape, the close button) goes to `closeHref` without the query.
 */
export function RouteDialog({
  closeHref,
  title,
  description,
  actions,
  children,
}: {
  closeHref: string;
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const router = useRouter();
  return (
    <Dialog
      open
      wide
      onClose={() => router.push(closeHref, { scroll: false })}
      title={title}
      description={description}
      actions={actions}
    >
      {children}
    </Dialog>
  );
}
