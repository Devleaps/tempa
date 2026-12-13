import { describe, expect, it } from "vitest";
import {
  POWERED_BY,
  base64Of,
  brandAssetUrl,
  brandAttributes,
  brandLogos,
  brandStyle,
  imageProblem,
  parseBranding,
  type Branding,
  type BrandTheme,
} from "./branding";

const THEME: BrandTheme = {
  dark: { accent: "#5b8cff", accent_hover: "#7aa2ff", on_accent: "#0c0b0a", accent_2: null },
  light: { accent: "#1a4fd6", on_accent: "#ffffff", accent_2: null },
};

const BRANDING: Branding = {
  tenant: "client-a",
  display_name: "Client A",
  accent: "#1a6dff",
  accent_2: null,
  has_logo_light: true,
  has_logo_dark: false,
  has_favicon: false,
  theme: THEME,
  adjustments: [],
  version: 1764400000,
  powered_by: POWERED_BY,
};

describe("a client's branding (#676)", () => {
  it("paints nothing for a tenant without branding: it looks as before", () => {
    expect(brandStyle(null)).toBeNull();
    expect(brandAttributes(null)).toEqual({});
    expect(brandAttributes(undefined)).toEqual({});
  });

  it("paints the derived colours as custom properties on a data-brand element", () => {
    const attributes = brandAttributes(BRANDING);
    expect(attributes["data-brand"]).toBe("");
    expect(attributes["data-brand-2"]).toBeUndefined();
    expect(attributes.style).toEqual({
      "--brand-accent": "#5b8cff",
      "--brand-accent-hover": "#7aa2ff",
      "--brand-on-accent": "#0c0b0a",
      "--brand-light-accent": "#1a4fd6",
    });
  });

  it("adds the second accent only when there is one", () => {
    const theme = {
      dark: { ...THEME.dark, accent_2: "#ffb547" },
      light: { ...THEME.light, accent_2: "#8a5a00" },
    };
    const attributes = brandAttributes({ theme });
    expect(attributes["data-brand-2"]).toBe("");
    expect(attributes.style).toMatchObject({
      "--brand-accent-2": "#ffb547",
      "--brand-light-accent-2": "#8a5a00",
    });
  });

  it("ignores a branding whose colours are not hex values: never free CSS in a style attribute", () => {
    for (const bad of ["red", "#fff", "#1a6dff;color:red", "url(javascript:x)", "var(--x)"]) {
      const theme = { ...THEME, dark: { ...THEME.dark, accent: bad } };
      expect(brandStyle(theme), bad).toBeNull();
      expect(brandAttributes({ theme }), bad).toEqual({});
      expect(parseBranding({ ...BRANDING, theme }), bad).toBeNull();
    }
    const second = { ...THEME, light: { ...THEME.light, accent_2: "expression(x)" } };
    expect(brandStyle(second)).toBeNull();
  });

  it("always says Powered by Tempa · Devleaps, whatever the answer says", () => {
    expect(parseBranding({ ...BRANDING, powered_by: "" })?.powered_by).toBe("Powered by Tempa · Devleaps");
    expect(parseBranding({ ...BRANDING, hide_powered_by: true })?.powered_by).toBe(POWERED_BY);
  });

  it("refuses an answer that is not a branding", () => {
    expect(parseBranding(null)).toBeNull();
    expect(parseBranding({ display_name: "x" })).toBeNull();
    expect(parseBranding({ ...BRANDING, tenant: "../x" })).toBeNull();
  });

  it("serves the logos from this app's origin, one variant standing in for the other", () => {
    expect(brandAssetUrl("client-a", "logo-light", 7)).toBe("/api/branding/client-a/logo-light?v=7");
    expect(brandLogos(BRANDING)).toEqual({
      light: "/api/branding/client-a/logo-light?v=1764400000",
      dark: "/api/branding/client-a/logo-light?v=1764400000",
    });
    expect(brandLogos({ ...BRANDING, has_logo_light: false })).toEqual({ light: null, dark: null });
  });

  it("refuses an SVG or a large file before it is sent, saying why", () => {
    expect(imageProblem({ type: "image/svg+xml", size: 100 })).toContain("SVG is not accepted");
    expect(imageProblem({ type: "image/gif", size: 100 })).toBe("Use a PNG or WebP image.");
    expect(imageProblem({ type: "image/png", size: 300 * 1024 })).toContain("256 KiB");
    expect(imageProblem({ type: "image/webp", size: 1024 })).toBeNull();
    expect(base64Of("data:image/png;base64,iVBORw0K")).toBe("iVBORw0K");
  });
});
