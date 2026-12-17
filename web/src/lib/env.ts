/**
 * tempa-web settings, all from the environment (docs/web.md). Read at request time, never inlined into the
 * browser bundle: nothing here is NEXT_PUBLIC_.
 */

import type { Theme } from "./theme";
import { DEFAULT_THEME, THEMES, isTheme } from "./theme";

/**
 * The public site's theme (TEMPA_WEB_THEME: orange, temper or red), also the console's theme for anyone who did
 * not pick one. Unset is Forge orange; a value that is not a theme is a configuration error, not a silent
 * fallback, so every page fails until it is fixed.
 */
export function siteTheme(): Theme {
  const value = process.env.TEMPA_WEB_THEME?.trim();
  if (!value) return DEFAULT_THEME;
  if (!isTheme(value)) {
    throw new Error(`TEMPA_WEB_THEME must be one of ${THEMES.join(", ")}; got "${value}"`);
  }
  return value;
}

export function isProduction(): boolean {
  return process.env.NODE_ENV === "production";
}

/** The bearer token tempa-api wants for counting a public page view (TEMPA-234); null when unset. */
export function funnelToken(): string | null {
  return process.env.TEMPA_WEB_FUNNEL_TOKEN?.trim() || null;
}

/** tempa-api base URL, reached server-side only. */
export function apiUrl(): string {
  return (process.env.TEMPA_API_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
}

export interface ConfigRepo {
  /** https://github.com/<org>/<repo> */
  url: string;
  branch: string;
}

/** The installation's config repo (`TEMPA_WEB_CONFIG_REPO_URL`) for the console's links; null when unset. */
export function configRepo(): ConfigRepo | null {
  const url = (process.env.TEMPA_WEB_CONFIG_REPO_URL ?? "").replace(/\/+$/, "");
  if (!url) return null;
  return { url, branch: process.env.TEMPA_WEB_CONFIG_BRANCH || "main" };
}

/**
 * A fixed API bearer token for local development without Entra (`scripts/web-dev-seed.py` mints one).
 * Refused in production: a production build never signs anyone in with it, whatever the environment says.
 */
export function devToken(): string | null {
  const token = process.env.TEMPA_WEB_DEV_TOKEN;
  if (!token) return null;
  if (isProduction()) return null;
  return token;
}
