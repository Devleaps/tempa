import type { MetadataRoute } from "next";
import { DOC_PATHS } from "@/lib/docs";
import { whyPages } from "@/lib/module-slots";
import { whyPaths } from "@/lib/positioning";
import { SITE_PAGES, siteUrl, sitemapFor } from "@/lib/product";

export const dynamic = "force-dynamic";

/** sitemap.xml (TEMPA-100): the public pages, with this site's own origin; the modules' positioning pages too. */
export default function sitemap(): MetadataRoute.Sitemap {
  return sitemapFor(siteUrl(), [...SITE_PAGES, ...whyPaths(whyPages()), ...DOC_PATHS]);
}
