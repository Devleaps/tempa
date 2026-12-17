"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { legacyConfigTarget } from "@/lib/config-pages";

/**
 * Old links into the one-page Config (`/config#billing` from Stripe and e-mails, `#source`, `#packs`,
 * bookmarks) go to the page that holds that part now. An anchor never reaches the server, so this runs in the
 * browser; the query (`?billing=success`) comes along.
 */
export function LegacyConfigAnchor() {
  const router = useRouter();
  useEffect(() => {
    const target = legacyConfigTarget(window.location.hash, window.location.search);
    if (target) router.replace(target);
  }, [router]);
  return null;
}
