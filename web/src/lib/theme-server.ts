import { cookies } from "next/headers";
import { siteTheme } from "./env";
import type { Mode, Theme } from "./theme";
import { MODE_COOKIE, THEME_COOKIE, parseMode, parseTheme } from "./theme";

/** The console's theme for this viewer: their pick from the cookie, else the site's theme. */
export async function consoleTheme(): Promise<Theme> {
  return parseTheme((await cookies()).get(THEME_COOKIE)?.value, siteTheme());
}

/** The console's appearance for this viewer: dark, light or the system's, from the cookie; dark without one. */
export async function consoleMode(): Promise<Mode> {
  return parseMode((await cookies()).get(MODE_COOKIE)?.value);
}
