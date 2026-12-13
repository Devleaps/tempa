import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { NavItem } from "@/lib/nav";
import type { Session } from "@/lib/session";
import { CONSOLE_SHELL_ID, MODE_COOKIE, THEME_COOKIE } from "@/lib/theme";
import { Sidebar } from "./sidebar";
import { ModeSwitch, ThemePicker, applyMode, applyTheme, listKey } from "./theme-picker";
import { Topbar } from "./topbar";

vi.mock("next/navigation", () => ({ usePathname: () => "/" }));

const ITEMS: NavItem[] = [{ href: "/", label: "Home", icon: "home", needs: null }];

const SESSION: Session = {
  sub: "zz-test-theme-picker",
  name: "Ada Example",
  email: "ada@example.com",
  accessExpiresAt: 0,
  via: "entra",
};

const noop = (): void => {};

describe("where the theme picker lives", () => {
  it("sits at the foot of the side menu, after the navigation, as a small button", () => {
    const html = renderToStaticMarkup(<Sidebar items={ITEMS} theme="temper" />);
    expect(html).toContain('aria-haspopup="listbox"');
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain("Temper blue");
    expect(html.indexOf('aria-haspopup="listbox"')).toBeGreaterThan(html.indexOf("Main navigation"));
  });

  it("is no longer in the header", () => {
    const html = renderToStaticMarkup(<Topbar session={SESSION} me={null} />);
    expect(html).not.toContain("listbox");
    expect(html).not.toContain("radiogroup");
    expect(html).not.toMatch(/Forge orange|Temper blue|Devleaps red/);
    expect(html).toContain("Sign out");
  });
});

describe("the theme picker", () => {
  it("shows the current theme on its button, labelled for screen readers", () => {
    const html = renderToStaticMarkup(<ThemePicker value="red" onChange={noop} />);
    expect(html).toContain("Theme: </span>Devleaps red");
    expect(html).not.toContain('role="listbox"');
  });

  it("opens a list of the three themes with the current one selected", () => {
    const html = renderToStaticMarkup(<ThemePicker value="temper" onChange={noop} defaultOpen />);
    expect(html).toContain('aria-expanded="true"');
    expect(html).toContain('role="listbox"');
    expect(html.match(/role="option"/g)).toHaveLength(3);
    for (const label of ["Forge orange", "Temper blue", "Devleaps red"]) expect(html).toContain(label);
    expect(html).toMatch(/id="[^"]*-temper" role="option" aria-selected="true"/);
    expect(html.match(/aria-selected="false"/g)).toHaveLength(2);
    expect(html).toMatch(/aria-activedescendant="[^"]*-temper"/);
  });

  it("stores the choice in the cookie and repaints the console, as before", () => {
    const shell = { dataset: { theme: "orange" } as DOMStringMap };
    const target = { cookie: "", getElementById: (id: string) => (id === CONSOLE_SHELL_ID ? shell : null) };
    applyTheme("red", target);
    expect(target.cookie).toMatch(new RegExp(`^${THEME_COOKIE}=red; Max-Age=31536000; Path=/`));
    expect(shell.dataset.theme).toBe("red");
  });

  it("still stores the choice when the console shell is not on the page", () => {
    const target = { cookie: "", getElementById: () => null };
    applyTheme("temper", target);
    expect(target.cookie).toContain(`${THEME_COOKIE}=temper`);
  });
});

describe("the dark and light switch", () => {
  it("sits under the theme picker in the side menu, with the viewer's mode pressed", () => {
    const html = renderToStaticMarkup(<Sidebar items={ITEMS} theme="temper" mode="light" />);
    expect(html).toContain('role="group" aria-label="Appearance"');
    expect(html.indexOf('aria-label="Appearance"')).toBeGreaterThan(html.indexOf('aria-haspopup="listbox"'));
    expect(html).toMatch(/aria-pressed="true" title="Light appearance"/);
    expect(html.match(/aria-pressed="false"/g)).toHaveLength(2);
  });

  it("offers dark, light and the system's, each named for screen readers", () => {
    const html = renderToStaticMarkup(<ModeSwitch value="dark" onChange={noop} />);
    for (const label of ["Dark", "Light", "System"])
      expect(html).toContain(`<span class="sr-only">${label}</span>`);
    expect(html).toMatch(/aria-pressed="true" title="Dark appearance"/);
  });

  it("is dark when the console does not say", () => {
    const html = renderToStaticMarkup(<Sidebar items={ITEMS} theme="orange" />);
    expect(html).toMatch(/aria-pressed="true" title="Dark appearance"/);
  });

  it("stores the choice in its own cookie and repaints the console without touching the theme", () => {
    const shell = { dataset: { theme: "red", mode: "dark" } as DOMStringMap };
    const target = { cookie: "", getElementById: (id: string) => (id === CONSOLE_SHELL_ID ? shell : null) };
    applyMode("system", target);
    expect(target.cookie).toMatch(new RegExp(`^${MODE_COOKIE}=system; Max-Age=31536000; Path=/`));
    expect(shell.dataset).toEqual({ theme: "red", mode: "system" });
  });
});

describe("the theme list's keys", () => {
  it("moves with the arrows and wraps around", () => {
    expect(listKey("ArrowDown", 0, 3)).toEqual({ move: 1 });
    expect(listKey("ArrowDown", 2, 3)).toEqual({ move: 0 });
    expect(listKey("ArrowUp", 0, 3)).toEqual({ move: 2 });
  });

  it("jumps to the ends with Home and End", () => {
    expect(listKey("Home", 2, 3)).toEqual({ move: 0 });
    expect(listKey("End", 0, 3)).toEqual({ move: 2 });
  });

  it("chooses with Enter or Space", () => {
    expect(listKey("Enter", 1, 3)).toEqual({ choose: true });
    expect(listKey(" ", 1, 3)).toEqual({ choose: true });
  });

  it("closes with Escape or Tab, and leaves other keys alone", () => {
    expect(listKey("Escape", 1, 3)).toEqual({ close: true });
    expect(listKey("Tab", 1, 3)).toEqual({ close: true });
    expect(listKey("a", 1, 3)).toBeNull();
  });
});
