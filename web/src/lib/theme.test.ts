import { afterEach, describe, expect, it, vi } from "vitest";
import { siteTheme } from "./env";
import {
  DEFAULT_MODE,
  DEFAULT_THEME,
  LIGHT_THEME_COLOR,
  MODES,
  MODE_COOKIE,
  THEMES,
  THEME_COLOR,
  THEME_COOKIE,
  consoleViewport,
  isMode,
  isTheme,
  modeCookie,
  parseMode,
  parseTheme,
  themeCookie,
} from "./theme";

describe("the three Tempa themes", () => {
  it("are Forge orange, Temper blue and Devleaps red, with orange the default", () => {
    expect(THEMES).toEqual(["orange", "temper", "red"]);
    expect(DEFAULT_THEME).toBe("orange");
  });

  it("knows a theme id and nothing else", () => {
    expect(isTheme("temper")).toBe(true);
    expect(isTheme("Temper")).toBe(false);
    expect(isTheme("dark")).toBe(false);
    expect(isTheme(undefined)).toBe(false);
  });
});

describe("the console's theme picker cookie", () => {
  it("reads a picked theme; no pick, junk or an old light/dark choice is the fallback", () => {
    expect(parseTheme("temper", "orange")).toBe("temper");
    expect(parseTheme("red", "orange")).toBe("red");
    expect(parseTheme(undefined, "orange")).toBe("orange");
    expect(parseTheme("", "red")).toBe("red");
    expect(parseTheme("dark", "orange")).toBe("orange");
    expect(parseTheme("system", "temper")).toBe("temper");
  });

  it("stores a pick for a year", () => {
    expect(themeCookie("red")).toBe(`${THEME_COOKIE}=red; Max-Age=31536000; Path=/; SameSite=Lax`);
  });

  it("round-trips every theme", () => {
    for (const theme of THEMES) {
      const value = themeCookie(theme).split(";")[0]!.split("=")[1];
      expect(parseTheme(value, "orange")).toBe(theme);
    }
  });
});

describe("the console's appearance (dark, light or the system's)", () => {
  it("is dark without a choice, and dark for anything it does not know", () => {
    expect(MODES).toEqual(["dark", "light", "system"]);
    expect(DEFAULT_MODE).toBe("dark");
    expect(parseMode(undefined)).toBe("dark");
    expect(parseMode("")).toBe("dark");
    expect(parseMode("Light")).toBe("dark");
    expect(parseMode("orange")).toBe("dark");
  });

  it("stores a pick for a year and round-trips every mode", () => {
    expect(modeCookie("light")).toBe(`${MODE_COOKIE}=light; Max-Age=31536000; Path=/; SameSite=Lax`);
    for (const mode of MODES) expect(parseMode(modeCookie(mode).split(";")[0]!.split("=")[1])).toBe(mode);
  });

  it("is kept apart from the colour theme: a mode is not a theme, nor a theme a mode", () => {
    expect(MODE_COOKIE).not.toBe(THEME_COOKIE);
    for (const mode of MODES) expect(isTheme(mode)).toBe(false);
    for (const theme of THEMES) expect(isMode(theme)).toBe(false);
  });

  it("paints the browser bar and native controls to match", () => {
    expect(consoleViewport("temper", "dark")).toEqual({
      themeColor: THEME_COLOR.temper,
      colorScheme: "dark",
    });
    expect(consoleViewport("temper", "light")).toEqual({
      themeColor: LIGHT_THEME_COLOR,
      colorScheme: "light",
    });
    expect(consoleViewport("red", "system")).toEqual({
      themeColor: [
        { media: "(prefers-color-scheme: light)", color: LIGHT_THEME_COLOR },
        { media: "(prefers-color-scheme: dark)", color: THEME_COLOR.red },
      ],
      colorScheme: "dark light",
    });
  });
});

describe("the site's theme (TEMPA_WEB_THEME)", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("is Forge orange when unset", () => {
    vi.stubEnv("TEMPA_WEB_THEME", "");
    expect(siteTheme()).toBe("orange");
  });

  it("is the configured theme", () => {
    vi.stubEnv("TEMPA_WEB_THEME", "temper");
    expect(siteTheme()).toBe("temper");
    vi.stubEnv("TEMPA_WEB_THEME", " red ");
    expect(siteTheme()).toBe("red");
  });

  it("refuses a value that is not a theme instead of silently falling back", () => {
    vi.stubEnv("TEMPA_WEB_THEME", "purple");
    expect(() => siteTheme()).toThrow(/TEMPA_WEB_THEME must be one of orange, temper, red/);
  });
});
