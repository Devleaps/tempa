import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import { PRODUCT, siteUrl } from "@/lib/product";
import { siteTheme } from "@/lib/env";
import { THEME_COLOR } from "@/lib/theme";
import { fontVariables } from "./fonts";

import "./globals.css";

/**
 * Icons, manifest and social image are the brand files from docs/Tempa-visuals, served from public/; name and
 * description come from the product copy (TEMPA-100). Read per request so the site URL (absolute og:image
 * URLs) comes from the runtime's TEMPA_WEB_URL, not the build.
 */
export function generateMetadata(): Metadata {
  return { ...metadata, metadataBase: new URL(siteUrl()) };
}

const metadata: Metadata = {
  title: { default: PRODUCT.fullName, template: `%s · ${PRODUCT.name}` },
  description: PRODUCT.description,
  applicationName: PRODUCT.name,
  icons: {
    icon: [
      { url: "/favicon.ico", sizes: "48x48" },
      { url: "/favicon.svg", type: "image/svg+xml" },
    ],
    apple: "/apple-touch-icon.png",
  },
  manifest: "/site.webmanifest",
  openGraph: {
    title: PRODUCT.fullName,
    description: PRODUCT.description,
    siteName: PRODUCT.fullName,
    images: [{ url: "/tempa-og-1200x630.png", width: 1200, height: 630, alt: PRODUCT.name }],
  },
};

// TEMPA_WEB_THEME is read per request, so one image serves any theme (never baked in at build time).
export const dynamic = "force-dynamic";

/** The browser bar is the site theme's page background. */
export function generateViewport(): Viewport {
  return { themeColor: THEME_COLOR[siteTheme()], colorScheme: "dark" };
}

/**
 * The whole site wears the theme from TEMPA_WEB_THEME (Forge orange by default). The console sets the viewer's
 * own pick on its shell, see (app)/layout.tsx.
 */
export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={fontVariables} data-theme={siteTheme()}>
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
