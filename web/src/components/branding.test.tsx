import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { Branding } from "@/lib/branding";
import { BrandHeader, PoweredBy } from "./branding";
import { Brand, Sidebar, SidebarFooter } from "./sidebar";

vi.mock("next/navigation", () => ({ usePathname: () => "/" }));

/** The foot of the side menu's column: what sits below the links, up to the end of the column. */
function footOfColumn(html: string): string {
  const [, rest] = html.split("data-sidebar-footer");
  return rest!.split("</aside>")[0]!;
}

const BRANDING: Branding = {
  tenant: "client-a",
  display_name: "Client A Group",
  accent: "#1a6dff",
  accent_2: "#ffb547",
  has_logo_light: true,
  has_logo_dark: false,
  has_favicon: false,
  theme: {
    dark: { accent: "#5b8cff", accent_hover: "#7aa2ff", on_accent: "#0c0b0a", accent_2: "#ffb547" },
    light: { accent: "#1a4fd6", on_accent: "#ffffff", accent_2: "#8a5a00" },
  },
  adjustments: [],
  version: 5,
  powered_by: "Powered by Tempa · Devleaps",
};

describe("the console shell's branding (#676)", () => {
  it("shows Tempa's lockup and the tenant's name without branding, exactly as before", () => {
    const plain = renderToStaticMarkup(<Brand tenant="Acme" />);
    expect(plain).toBe(renderToStaticMarkup(<Brand tenant="Acme" branding={null} />));
    expect(plain).toContain('aria-label="Tempa home, Acme"');
    expect(plain).not.toContain("Powered by");
    const sidebar = renderToStaticMarkup(<Sidebar items={[]} theme="orange" tenant="Acme" />);
    expect(sidebar).not.toContain("Powered by");
  });

  it("shows a branded client's logo and display name, with Powered by Tempa · Devleaps", () => {
    const html = renderToStaticMarkup(
      <Sidebar items={[]} theme="orange" tenant="client-a" branding={BRANDING} />,
    );
    expect(html).toContain("Client A Group");
    expect(html).toContain('src="/api/branding/client-a/logo-light?v=5"');
    expect(html).toContain("Powered by Tempa · Devleaps");
    expect(html).not.toContain('aria-label="Tempa home, client-a"');
  });

  it("puts Powered by in the theme picker's place at the foot of a branded side menu, and keeps Appearance", () => {
    const html = renderToStaticMarkup(
      <Sidebar items={[]} theme="orange" mode="light" tenant="client-a" branding={BRANDING} />,
    );
    // The brand's derived colours override the theme, so the picker would do nothing.
    expect(html).not.toContain("Theme: ");
    expect(html).not.toContain('aria-haspopup="listbox"');
    const foot = footOfColumn(html);
    expect(foot).toContain("Powered by Tempa · Devleaps");
    expect(foot).toContain('role="group" aria-label="Appearance"');
    expect(foot.indexOf("Powered by")).toBeLessThan(foot.indexOf("Appearance"));
    // Not again under the logo in the column; the phone-width bar keeps its own (the column is hidden there).
    expect(html.match(/data-powered-by/g)).toHaveLength(2);
  });

  it("keeps the theme picker and no Powered by at the foot of an unbranded side menu", () => {
    const html = renderToStaticMarkup(<Sidebar items={[]} theme="orange" tenant="Acme" />);
    const foot = footOfColumn(html);
    expect(foot).toContain("Theme: ");
    expect(foot).toContain('role="group" aria-label="Appearance"');
    expect(foot).not.toContain("Powered by");
  });

  it("gives the phone drawer the same foot as the column", () => {
    const theme = vi.fn();
    const mode = vi.fn();
    const branded = renderToStaticMarkup(
      <SidebarFooter branded theme="orange" mode="dark" onTheme={theme} onMode={mode} />,
    );
    expect(branded).toContain("Powered by Tempa · Devleaps");
    expect(branded).toContain('aria-label="Appearance"');
    expect(branded).not.toContain("Theme: ");
    const plain = renderToStaticMarkup(
      <SidebarFooter branded={false} theme="orange" mode="dark" onTheme={theme} onMode={mode} />,
    );
    expect(plain).toContain("Theme: ");
    expect(plain).toContain('aria-label="Appearance"');
    expect(plain).not.toContain("Powered by");
  });

  it("shows the name alone for a client without a logo", () => {
    const html = renderToStaticMarkup(<BrandHeader branding={{ ...BRANDING, has_logo_light: false }} />);
    expect(html).toContain("Client A Group");
    expect(html).not.toContain("<img");
  });

  it("has no way to hide Powered by", () => {
    const html = renderToStaticMarkup(<PoweredBy className="hidden-by-nobody" />);
    expect(html).toContain("Powered by Tempa · Devleaps");
    expect(html).toContain("data-powered-by");
  });
});
