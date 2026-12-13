/**
 * A partner's client's branding (#676): its display name, logos and colours, set by the partner that manages it
 * (tempa-api `services/branding.py`). tempa-api derives the whole token set for the dark and the light mode with
 * the contrast checks; this module only turns those colours into CSS custom properties on the element that
 * carries `data-brand`, and globals.css maps them onto the theme tokens ("Branded tenants"). Painted on the
 * server, so the first response already has the client's colours.
 *
 * Every value that reaches a style attribute is checked to be a `#rrggbb` hex here too: a branding with anything
 * else is ignored, and the page looks as Tempa does. "Powered by Tempa · Devleaps" goes with every branded
 * surface; there is no setting that hides it.
 */
import type { CSSProperties } from "react";

export const POWERED_BY = "Powered by Tempa · Devleaps";

/** The images, by their path segment in `/api/branding/<tenant>/<asset>` (and tempa-api's asset route). */
export const BRAND_ASSETS = ["logo-light", "logo-dark", "favicon"] as const;
export type BrandAsset = (typeof BRAND_ASSETS)[number];

/** The image types tempa-api serves; anything else is never passed on. */
export const BRAND_IMAGE_TYPES = ["image/png", "image/webp"] as const;

/** At most 256 KiB per image, as tempa-api (`MAX_IMAGE_BYTES`). */
export const MAX_IMAGE_BYTES = 256 * 1024;

export interface BrandTheme {
  dark: { accent: string; accent_hover: string; on_accent: string; accent_2: string | null };
  light: { accent: string; on_accent: string; accent_2: string | null };
}

/** `GET /v1/branding/{tenant}`, `GET /v1/tenant/branding`'s `branding`, the client detail's `branding`. */
export interface Branding {
  tenant: string;
  display_name: string;
  accent: string;
  accent_2: string | null;
  has_logo_light: boolean;
  has_logo_dark: boolean;
  has_favicon: boolean;
  theme: BrandTheme;
  /** Colours tempa-api moved to reach 4.5:1, one sentence each. */
  adjustments: string[];
  /** Changes with every save: added to the images' URLs so a new logo shows at once. */
  version: number;
  updated_at?: string | null;
  powered_by: string;
}

export interface TenantBranding {
  tenant: string;
  branding: Branding | null;
}

/** `POST /v1/partner/clients/{id}/branding/preview`: what the colours give, nothing saved. */
export interface BrandingPreview {
  accent: string;
  accent_2: string | null;
  theme: BrandTheme;
  adjustments: string[];
  powered_by: string;
}

/**
 * `PUT /v1/partner/clients/{id}/branding`. Images are base64 PNG or WebP: absent keeps the one there, null
 * removes it.
 */
export interface BrandingChange {
  display_name: string;
  accent: string;
  accent_2: string | null;
  logo_light?: string | null;
  logo_dark?: string | null;
  favicon?: string | null;
}

const HEX = /^#[0-9a-fA-F]{6}$/;
const TENANT = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

export function isHex(value: unknown): value is string {
  return typeof value === "string" && HEX.test(value);
}

function themeIsHex(theme: BrandTheme): boolean {
  const { dark, light } = theme;
  const required = [dark.accent, dark.accent_hover, dark.on_accent, light.accent];
  const optional = [dark.accent_2, light.accent_2];
  return required.every(isHex) && optional.every((c) => c === null || c === undefined || isHex(c));
}

/**
 * The custom properties a branded element carries (globals.css maps them onto `--accent` and friends per mode);
 * null without branding or with a value that is not a hex colour.
 */
export function brandStyle(theme: BrandTheme | null | undefined): BrandStyle | null {
  if (!theme || !themeIsHex(theme)) return null;
  const style: BrandStyle = {
    "--brand-accent": theme.dark.accent,
    "--brand-accent-hover": theme.dark.accent_hover,
    "--brand-on-accent": theme.dark.on_accent,
    "--brand-light-accent": theme.light.accent,
  };
  if (theme.dark.accent_2 && theme.light.accent_2) {
    style["--brand-accent-2"] = theme.dark.accent_2;
    style["--brand-light-accent-2"] = theme.light.accent_2;
  }
  return style;
}

/** The `--brand-*` custom properties on a branded element, as React's style prop takes them. */
export type BrandStyle = CSSProperties & Record<`--brand-${string}`, string>;

export interface BrandAttributes {
  "data-brand"?: "";
  "data-brand-2"?: "";
  style?: CSSProperties;
}

/**
 * The attributes that paint a branding on an element: `data-brand` (and `data-brand-2` with a second accent) and
 * the custom properties. Nothing without branding, so an unbranded tenant's element is exactly as before.
 */
export function brandAttributes(branding: Pick<Branding, "theme"> | null | undefined): BrandAttributes {
  const style = brandStyle(branding?.theme);
  if (!branding || !style) return {};
  const second = "--brand-accent-2" in style;
  return { "data-brand": "", ...(second ? { "data-brand-2": "" } : {}), style };
}

/** Same-origin URL of one image (tempa-web's proxy to tempa-api), with the branding's version against stale caches. */
export function brandAssetUrl(tenant: string, asset: BrandAsset, version: number): string {
  return `/api/branding/${encodeURIComponent(tenant)}/${asset}?v=${Math.max(0, Math.trunc(version))}`;
}

export function isTenantSlug(value: unknown): value is string {
  return typeof value === "string" && TENANT.test(value);
}

export function isBrandAsset(value: unknown): value is BrandAsset {
  return typeof value === "string" && (BRAND_ASSETS as readonly string[]).includes(value);
}

export interface BrandLogos {
  /** For a light ground. */
  light: string | null;
  /** For a dark ground. */
  dark: string | null;
}

/** The logo URLs; a missing variant falls back to the other, so a single logo shows in both modes. */
export function brandLogos(branding: Branding): BrandLogos {
  const url = (asset: BrandAsset) => brandAssetUrl(branding.tenant, asset, branding.version);
  const light = branding.has_logo_light ? url("logo-light") : null;
  const dark = branding.has_logo_dark ? url("logo-dark") : null;
  return { light: light ?? dark, dark: dark ?? light };
}

/** A usable branding from an untrusted answer: the right shape and hex colours, else null (the Tempa look). */
export function parseBranding(value: unknown): Branding | null {
  if (!value || typeof value !== "object") return null;
  const b = value as Partial<Branding>;
  if (typeof b.display_name !== "string" || !isTenantSlug(b.tenant) || !b.theme) return null;
  if (!brandStyle(b.theme)) return null;
  return {
    tenant: b.tenant,
    display_name: b.display_name,
    accent: isHex(b.accent) ? b.accent : b.theme.dark.accent,
    accent_2: isHex(b.accent_2) ? b.accent_2 : null,
    has_logo_light: b.has_logo_light === true,
    has_logo_dark: b.has_logo_dark === true,
    has_favicon: b.has_favicon === true,
    theme: b.theme,
    adjustments: Array.isArray(b.adjustments) ? b.adjustments.filter((a) => typeof a === "string") : [],
    version: typeof b.version === "number" ? b.version : 0,
    updated_at: typeof b.updated_at === "string" ? b.updated_at : null,
    powered_by: POWERED_BY,
  };
}

/** A file the partner picked: refused here when it is not PNG or WebP or too large (tempa-api checks again). */
export function imageProblem(file: { type: string; size: number }): string | null {
  if (!(BRAND_IMAGE_TYPES as readonly string[]).includes(file.type)) {
    return file.type === "image/svg+xml"
      ? "SVG is not accepted (Tempa has no SVG sanitiser). Use a PNG or WebP."
      : "Use a PNG or WebP image.";
  }
  if (file.size > MAX_IMAGE_BYTES) return `The image is larger than ${MAX_IMAGE_BYTES / 1024} KiB.`;
  return null;
}

/** The base64 of a data URL from FileReader, as tempa-api takes images. */
export function base64Of(dataUrl: string): string {
  const comma = dataUrl.indexOf(",");
  return comma === -1 ? "" : dataUrl.slice(comma + 1);
}
