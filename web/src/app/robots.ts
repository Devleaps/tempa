import type { MetadataRoute } from "next";
import { robotsFor, siteUrl } from "@/lib/product";

// Read per request, so TEMPA_WEB_URL (and with it, whether this is production) comes from the runtime.
export const dynamic = "force-dynamic";

/** robots.txt (TEMPA-100): the public pages of the production site only. */
export default function robots(): MetadataRoute.Robots {
  return robotsFor(siteUrl());
}
