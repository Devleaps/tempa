/**
 * Module slots (docs/modules.md, Slots): the places on core pages a module fills without the core knowing it. A
 * module brings `web/app/_slots/<id>.tsx`, which exports `slots: ModuleSlots`; web/scripts/modules.mjs lists every
 * module's in `src/generated/module-slots.ts` (`MODULE_SLOTS`), empty in the Community console. The core renders
 * what is there and nothing else, so a build without modules has no card, tab or link to a page it lacks.
 *
 * Server only: a slot's components load their own data with the viewer's token (`load`), so a client component
 * never imports this file.
 */
import "server-only";
import type { ComponentType } from "react";
import { MODULE_SLOTS } from "@/generated/module-slots";
import type { Me, OperatorTenantDetail } from "./api-types";
import { APPLY_ACTION, type Action } from "./home";
import { hasFeature, type Installation } from "./nav";
import { WHY_PAGES, type WhyPage } from "./positioning";
import { TRUST_PAGES } from "./trust";

/** A tab a module adds to a core page's tab bar: shown where the installation has `feature` (none: always). */
export interface ModuleLink {
  href: string;
  label: string;
  feature?: string;
}

export interface ModuleSlots {
  /** Below the operator console's tenant list (`/operator`), for operators, inside the page's QueryProvider. */
  operatorTenants?: ComponentType<{ me: Me }>;
  /**
   * On a tenant's page in the operator console, after its operator settings, inside the page's QueryProvider:
   * a card that changes the tenant updates `["operator", "tenant", id]` and invalidates `["operator"]`.
   */
  operatorTenant?: ComponentType<{ me: Me; tenant: OperatorTenantDetail }>;
  /** On the People page, above the node's people, for whoever may read the members. */
  people?: ComponentType<{ me: Me }>;
  /** Tabs of the operator console, after the core's. */
  operatorLinks?: readonly ModuleLink[];
  /**
   * Settings pages, before the core's. The first one shown is where Settings opens, and it stands in for the
   * core's Limits and retention page: the module's page shows the limits and retention too.
   */
  settingsLinks?: readonly ModuleLink[];
  /** The public pages' call to action; null leaves the core's (apply for access through the contact page). */
  publicAction?: () => Promise<Action | null>;
  /** Sign-in refusals a module explains on a public page of its own: the reason tempa-api gave, and that page. */
  loginErrorPages?: Readonly<Record<string, string>>;
  /**
   * The public page whose form starts a sign-in to create an organisation (`signup=1`): a start that cannot be
   * made (`not_configured`) goes back there instead of to /login.
   */
  signupPage?: string;
  /**
   * The module's own public trust pages (such as a hosted service's sub-processors and legal documents): linked in
   * the public footer and from the core's trust pages, after the core's own.
   */
  trustPages?: readonly PageLink[];
  /**
   * The module's own positioning pages (such as a hosted service's page about where it runs), served at
   * `/why/<slug>` and listed on /why, on the other positioning pages and in the sitemap, after the core's.
   */
  whyPages?: readonly WhyPage[];
}

/** A link to a public page. */
export interface PageLink {
  href: string;
  label: string;
}

type ComponentSlot = "operatorTenants" | "operatorTenant" | "people";

/** The components the modules put in one slot, in the order of the modules' ids. */
export function slotComponents<K extends ComponentSlot>(
  name: K,
  slots: readonly ModuleSlots[] = MODULE_SLOTS,
): NonNullable<ModuleSlots[K]>[] {
  return slots.flatMap((s) => (s[name] ? [s[name] as NonNullable<ModuleSlots[K]>] : []));
}

/** The modules' tabs for one tab bar that this installation has. */
export function moduleLinks(
  name: "operatorLinks" | "settingsLinks",
  installation: Installation,
  slots: readonly ModuleSlots[] = MODULE_SLOTS,
): ModuleLink[] {
  return slots
    .flatMap((s) => s[name] ?? [])
    .filter((link) => !link.feature || hasFeature(installation, link.feature));
}

/**
 * The public pages' call to action: the first one a module gives, else the core's application for access. A
 * module that fails gives none.
 */
export async function publicAction(slots: readonly ModuleSlots[] = MODULE_SLOTS): Promise<Action> {
  for (const slot of slots) {
    if (!slot.publicAction) continue;
    const action = await slot.publicAction().catch(() => null);
    if (action) return action;
  }
  return APPLY_ACTION;
}

/** The public page of a module that explains this sign-in refusal, or null: the login page explains it. */
export function loginErrorPage(
  reason: string | null,
  slots: readonly ModuleSlots[] = MODULE_SLOTS,
): string | null {
  if (!reason) return null;
  for (const slot of slots) {
    const pages = slot.loginErrorPages;
    if (pages && Object.hasOwn(pages, reason)) return pages[reason] ?? null;
  }
  return null;
}

/** The trust pages this build serves: the core's (`TRUST_PAGES`), then every module's, in the order of the ids. */
export function trustPages(slots: readonly ModuleSlots[] = MODULE_SLOTS): PageLink[] {
  return [...TRUST_PAGES, ...slots.flatMap((s) => s.trustPages ?? [])];
}

/**
 * The positioning pages this build serves: the core's (`WHY_PAGES`), then every module's, in the order of the ids.
 * A module's page never replaces a core page: a slug the core already has is left out.
 */
export function whyPages(slots: readonly ModuleSlots[] = MODULE_SLOTS): WhyPage[] {
  const core = new Set(WHY_PAGES.map((page) => page.slug));
  return [...WHY_PAGES, ...slots.flatMap((s) => s.whyPages ?? []).filter((page) => !core.has(page.slug))];
}

/** Where a sign-in to create an organisation that cannot start goes back to: a module's page, else /login. */
export function signupStartPage(slots: readonly ModuleSlots[] = MODULE_SLOTS): string {
  return slots.find((slot) => slot.signupPage)?.signupPage ?? "/login";
}
