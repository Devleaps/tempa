import type { MetadataRoute } from "next";
import { MODULE_PUBLIC_PAGES } from "@/generated/module-pages";

interface PublicHarness {
  id: string;
  name: string;
  /** As the capability matrix has it (`api/tempa_api/harnesses.json`). */
  supported: boolean;
  /**
   * The plugin installs from the private `Devleaps/tempa` (docs/install.md), so a developer needs access granted
   * by Devleaps first (TEMPA-268). False once the harness has a public plugin repository, as TEMPA-171 did for two.
   */
  alpha: boolean;
  /**
   * The lock-down pack `tempa lockdown` writes (`client/src/lockdown/`): `pack` makes Tempa's hooks mandatory,
   * `advisory` is one a developer can bypass (the matrix's `lock-down-advisory`), null is none yet (TEMPA-284).
   */
  lockDown: "pack" | "advisory" | null;
}

/**
 * The coding harnesses as the public pages name them. `supported` must match the capability matrix
 * (`api/tempa_api/harnesses.json`) and `lockDown` the client's packs (tests check both), so a page never claims a
 * harness or a lock-down pack Tempa does not have yet.
 */
export const HARNESSES = [
  { id: "claude-code", name: "Claude Code", supported: true, alpha: false, lockDown: "pack" },
  { id: "codex", name: "Codex", supported: true, alpha: true, lockDown: "pack" },
  { id: "copilot", name: "GitHub Copilot", supported: true, alpha: false, lockDown: "pack" },
  { id: "gemini-cli", name: "Gemini CLI", supported: true, alpha: true, lockDown: "advisory" },
  { id: "antigravity", name: "Antigravity", supported: true, alpha: true, lockDown: "advisory" },
] as const satisfies readonly PublicHarness[];

/** "A", "A and B", "A, B and C" */
export function listNames(names: readonly string[]): string {
  if (names.length < 2) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

const harnessNames = (keep: (h: PublicHarness) => boolean): string[] =>
  (HARNESSES as readonly PublicHarness[]).filter((h) => h.supported && keep(h)).map((h) => h.name);

/** Supported harnesses out of alpha: the ones Tempa has been used with most. */
export const GENERAL_HARNESSES: readonly string[] = harnessNames((h) => !h.alpha);
/**
 * Supported harnesses in alpha: each installs from its own public repository and is released with every release,
 * but has had less use (TEMPA-268).
 */
export const ALPHA_HARNESSES: readonly string[] = harnessNames((h) => h.alpha);

export const ALPHA_NOTE = ALPHA_HARNESSES.length
  ? `${listNames(ALPHA_HARNESSES)} ${ALPHA_HARNESSES.length > 1 ? "are" : "is"} in alpha: ${ALPHA_HARNESSES.length > 1 ? "they work" : "it works"}, but ${ALPHA_HARNESSES.length > 1 ? "have" : "has"} had less use than the others.`
  : "";

function lockDownNote(): string {
  const mandatory = harnessNames((h) => h.lockDown === "pack");
  const advisory = harnessNames((h) => h.lockDown === "advisory");
  const none = harnessNames((h) => h.lockDown === null);
  const sentences: string[] = [];
  if (mandatory.length)
    sentences.push(
      `Lock-down packs for your device management make Tempa's hooks mandatory in ${listNames(mandatory)}.`,
    );
  if (advisory.length)
    sentences.push(
      `${advisory.length > 1 ? "The packs" : "The pack"} for ${listNames(advisory)} ${advisory.length > 1 ? "are" : "is"} advisory: a developer can get around ${advisory.length > 1 ? "them" : "it"}.`,
    );
  if (none.length)
    sentences.push(`${listNames(none)} ${none.length > 1 ? "have" : "has"} no lock-down pack yet.`);
  return sentences.join(" ");
}

/** What the lock-down packs do per harness, said once for /security and /why (TEMPA-284). */
export const LOCK_DOWN_NOTE = lockDownNote();

/**
 * The product's name, maker, domain and copy for the public pages, in one place (TEMPA-100, decided on
 * 2026-11-03): **Tempa**, "Tempa by Devleaps" where the maker matters, on tempa.devleaps.nl. The public pages
 * and the docs are served by tempa-web on that host, the admin app after sign-in, and tempa-api keeps `/v1/`,
 * `/mcp`, `/device` and `/.well-known/` on the same host (docs/web.md, Domain and naming).
 */
export const PRODUCT = {
  name: "Tempa",
  maker: "Devleaps",
  fullName: "Tempa by Devleaps",
  domain: "tempa.devleaps.nl",
  tagline: "One set of standards and guardrails for every coding agent your developers use.",
  /**
   * True of every installation; where and by whom one is hosted is the installation's own story (a module's
   * pages). Say "evidence of controlled, documented use", never "AI Act compliance".
   */
  promise: "It works with the subscriptions your developers already have.",
  /** The one-sentence description for search results and link previews. */
  description: `Tempa is one control plane for the coding agents your developers use: standards, skills, guardrails and company context for ${listNames(GENERAL_HARNESSES)}${ALPHA_HARNESSES.length ? ` (${listNames(ALPHA_HARNESSES)} in alpha)` : ""}, per team.`,
} as const;

/**
 * Whether the public pages show pricing: only when a module brings the `/pricing` page (Tempa Cloud's packages
 * and prices, in the cloud module). Without it there is no pricing link anywhere and no `/pricing` in the sitemap.
 */
export const PRICING_PUBLIC = MODULE_PUBLIC_PAGES.includes("/pricing");

/** The public pages' main navigation, in the header and the footer. */
export const PUBLIC_NAV: readonly { href: string; label: string }[] = [
  { href: "/why", label: "Why Tempa" }, // the positioning pages (TEMPA-103)
  { href: "/docs", label: "Docs" }, // the public docs (TEMPA-104)
  ...(PRICING_PUBLIC ? [{ href: "/pricing", label: "Pricing" }] : []),
  { href: "/status", label: "Status" },
];

/** The maker's public mailbox: where a visitor writes when the installation names no contact of its own. */
export const MAKER_EMAIL = "hello@devleaps.nl";

/** Where a visitor reaches the people behind this site; `TEMPA_WEB_CONTACT_URL` overrides it. */
export function contactUrl(env: Record<string, string | undefined> = process.env): string {
  const configured = env.TEMPA_WEB_CONTACT_URL?.trim();
  if (configured && /^(https:\/\/|mailto:)/.test(configured)) return configured;
  return `mailto:${MAKER_EMAIL}`;
}

/**
 * A public template for a config repository (MIT, fictional `example` tenant): what a platform owner copies to
 * start one. Never a default source: a config source is what Tempa enforces, so each tenant syncs its own copy.
 */
export const CONFIG_TEMPLATE_URL = "https://github.com/Devleaps/tempa-config-template";

/** The contact URL as people read it: the address of a `mailto:`, else "Contact". */
export function contactLabel(url: string): string {
  return url.startsWith("mailto:") ? url.slice("mailto:".length) : "Contact";
}

/**
 * The open-source core's repository: `TEMPA_WEB_SOURCE_URL`, an `https://` URL. Set: the public header links to
 * it ("GitHub") and the home page says the core is open source under the EUPL. Unset, the default while the
 * repository is still private (it goes public only after the readiness review, TEMPA-347): neither appears, so
 * no page points at a repository a visitor cannot open.
 */
export function sourceUrl(env: Record<string, string | undefined> = process.env): string | null {
  const configured = env.TEMPA_WEB_SOURCE_URL?.trim();
  return configured && /^https:\/\/[^\s"<>]+$/.test(configured) ? configured : null;
}

/** The site's origin: `TEMPA_WEB_URL` (as every redirect uses), else the product's own domain. */
export function siteUrl(env: Record<string, string | undefined> = process.env): string {
  const fallback = `https://${PRODUCT.domain}`;
  const configured = env.TEMPA_WEB_URL?.trim();
  if (!configured) return fallback;
  try {
    const url = new URL(configured);
    return url.protocol === "https:" || url.protocol === "http:" ? url.origin : fallback;
  } catch {
    return fallback;
  }
}

/** Only the production host is indexed; dev and local runs keep out of search engines. */
export function isProductionSite(site: string): boolean {
  return new URL(site).host === PRODUCT.domain;
}

/** The public pages a search engine may index, in the order of the sitemap. */
export const SITE_PAGES: readonly string[] = [
  "/",
  "/why",
  "/docs",
  // The public pages the build's modules bring (a hosted service's sub-processors and legal pages among them), but
  // the home page, which is "/" to a visitor.
  ...MODULE_PUBLIC_PAGES.filter((path) => path !== "/home"),
  "/status",
  "/security", // the trust pages (TEMPA-107)
  "/privacy/collected", // what Tempa collects (TEMPA-292)
  "/contact", // contact and demo requests (TEMPA-109)
];

/**
 * robots.txt: on production the public pages and nothing else; elsewhere nothing at all. The home page is
 * `/$` (an exact match), or it would allow every path.
 */
export function robotsFor(site: string): MetadataRoute.Robots {
  if (!isProductionSite(site)) return { rules: { userAgent: "*", disallow: "/" } };
  const allow = SITE_PAGES.map((path) => (path === "/" ? "/$" : path));
  return {
    rules: { userAgent: "*", allow, disallow: "/" },
    sitemap: `${site}/sitemap.xml`,
  };
}

/**
 * sitemap.xml: the public pages as absolute URLs. robots.txt allows each of `SITE_PAGES` as a prefix (except
 * the home page), so the pages below one (`/why/...`) only need listing here.
 */
export function sitemapFor(site: string, pages: readonly string[] = SITE_PAGES): MetadataRoute.Sitemap {
  return [...new Set(pages)].map((path) => ({ url: `${site}${path}` }));
}
