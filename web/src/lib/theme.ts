/**
 * The three Tempa themes (docs/design-system): one dark-first look in three colours. The public site wears one
 * theme, set with TEMPA_WEB_THEME (see env.ts; Forge orange when unset). In the console everyone picks their
 * own with the theme picker; the choice lives in a cookie per browser, so the server renders the console's
 * data-theme right away and there is no flash of the wrong colour. Without a choice the console wears the
 * site's theme.
 */

export const THEMES = ["orange", "temper", "red"] as const;
export type Theme = (typeof THEMES)[number];

export const DEFAULT_THEME: Theme = "orange";

export const THEME_LABELS: Record<Theme, string> = {
  orange: "Forge orange",
  temper: "Temper blue",
  red: "Devleaps red",
};

/** Each theme's accent, for the picker's swatches (the page itself only ever uses the tokens). */
export const THEME_SWATCH: Record<Theme, string> = {
  orange: "#FF7A1A",
  temper: "#5B8CFF",
  red: "#FF4648",
};

/** The browser bar colour: the theme's page background. */
export const THEME_COLOR: Record<Theme, string> = {
  orange: "#0C0B0A",
  temper: "#0B0D12",
  red: "#0C0B0A",
};

/** The element that carries the console's data-theme; the picker repaints it without a reload. */
export const CONSOLE_SHELL_ID = "tempa-console";

export const THEME_COOKIE = "tempa-theme";
const ONE_YEAR = 60 * 60 * 24 * 365;

export function isTheme(value: unknown): value is Theme {
  return typeof value === "string" && (THEMES as readonly string[]).includes(value);
}

/** The cookie's value as a theme; no choice or anything unknown (an old "light" or "dark") is the fallback. */
export function parseTheme(value: string | null | undefined, fallback: Theme): Theme {
  return isTheme(value) ? value : fallback;
}

/** A `document.cookie` assignment that stores the choice for a year. */
export function themeCookie(theme: Theme): string {
  return `${THEME_COOKIE}=${theme}; Max-Age=${ONE_YEAR}; Path=/; SameSite=Lax`;
}

/**
 * The console's appearance, next to its colour: dark (the forge, and the default), light, or whatever the
 * operating system prefers. Every colour theme has both; the public site stays dark. Like the theme it lives in a
 * cookie per browser, so the server renders the console's data-mode right away.
 */
export const MODES = ["dark", "light", "system"] as const;
export type Mode = (typeof MODES)[number];

export const DEFAULT_MODE: Mode = "dark";

export const MODE_LABELS: Record<Mode, string> = {
  dark: "Dark",
  light: "Light",
  system: "System",
};

/** The light mode's page background, for the browser bar (the same in every colour theme). */
export const LIGHT_THEME_COLOR = "#F4F5F7";

export const MODE_COOKIE = "tempa-mode";

export function isMode(value: unknown): value is Mode {
  return typeof value === "string" && (MODES as readonly string[]).includes(value);
}

/** The cookie's value as a mode; no choice or anything unknown is dark. */
export function parseMode(value: string | null | undefined): Mode {
  return isMode(value) ? value : DEFAULT_MODE;
}

/** A `document.cookie` assignment that stores the mode for a year. */
export function modeCookie(mode: Mode): string {
  return `${MODE_COOKIE}=${mode}; Max-Age=${ONE_YEAR}; Path=/; SameSite=Lax`;
}

export interface ConsoleViewport {
  themeColor: string | { media: string; color: string }[];
  colorScheme: "dark" | "light" | "dark light";
}

/** The browser bar and native controls (scrollbars, form fields) for the console in this theme and mode. */
export function consoleViewport(theme: Theme, mode: Mode): ConsoleViewport {
  if (mode === "dark") return { themeColor: THEME_COLOR[theme], colorScheme: "dark" };
  if (mode === "light") return { themeColor: LIGHT_THEME_COLOR, colorScheme: "light" };
  return {
    themeColor: [
      { media: "(prefers-color-scheme: light)", color: LIGHT_THEME_COLOR },
      { media: "(prefers-color-scheme: dark)", color: THEME_COLOR[theme] },
    ],
    colorScheme: "dark light",
  };
}
