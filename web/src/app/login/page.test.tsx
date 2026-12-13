import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Branding } from "@/lib/branding";

const state = vi.hoisted(() => ({ asked: [] as unknown[], branding: null as unknown }));

vi.mock("@/lib/branding-server", () => ({
  publicBranding: async (tenant: unknown) => {
    state.asked.push(tenant);
    return state.branding;
  },
}));
vi.mock("@/lib/tempa-login", () => ({ apiPublicUrl: () => null }));

const { default: LoginPage, generateMetadata } = await import("./page");

type Query = Record<string, string>;

async function render(query: Query): Promise<string> {
  return renderToStaticMarkup(await LoginPage({ searchParams: Promise.resolve(query) }));
}

const BRANDING: Branding = {
  tenant: "client-a",
  display_name: "Client A Group",
  accent: "#1a6dff",
  accent_2: null,
  has_logo_light: false,
  has_logo_dark: true,
  has_favicon: true,
  theme: {
    dark: { accent: "#5b8cff", accent_hover: "#7aa2ff", on_accent: "#0c0b0a", accent_2: null },
    light: { accent: "#1a4fd6", on_accent: "#ffffff", accent_2: null },
  },
  adjustments: [],
  version: 9,
  powered_by: "Powered by Tempa · Devleaps",
};

describe("the sign-in page's branding (#676)", () => {
  beforeEach(() => {
    state.asked = [];
    state.branding = null;
  });

  it("looks as before without a tenant, and asks for no branding", async () => {
    const html = await render({});
    expect(html).toContain('aria-label="Tempa"');
    expect(html).not.toContain("Powered by Tempa");
    expect(html).not.toContain("data-brand");
    expect(state.asked).toEqual([]);
    expect(await generateMetadata({ searchParams: Promise.resolve({}) })).toEqual({ title: "Sign in" });
  });

  it("looks as before for a tenant without branding", async () => {
    const html = await render({ tenant: "acme" });
    expect(state.asked).toEqual(["acme"]);
    expect(html).toContain('aria-label="Tempa"');
    expect(html).not.toContain("Powered by Tempa");
    expect(html).not.toContain("data-brand");
  });

  it("shows a branded client's logo, name and colours once the tenant is known, with Powered by", async () => {
    state.branding = BRANDING;
    const html = await render({ tenant: "client-a" });
    expect(html).toContain("Client A Group");
    expect(html).toContain('src="/api/branding/client-a/logo-dark?v=9"');
    expect(html).toContain('data-brand=""');
    expect(html).toContain("--brand-accent:#5b8cff");
    expect(html).toContain("Powered by Tempa · Devleaps");
    const meta = await generateMetadata({ searchParams: Promise.resolve({ tenant: "client-a" }) });
    expect(meta.title).toBe("Sign in · Client A Group");
    expect(meta.icons).toEqual({ icon: "/api/branding/client-a/favicon?v=9" });
  });

  it("never asks for the branding of something that is not a tenant id", async () => {
    await render({ tenant: "../etc" });
    expect(state.asked).toEqual([]);
  });
});
