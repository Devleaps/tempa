"use client";

import {
  BarChart3,
  Bell,
  Cable,
  ClipboardCheck,
  EyeOff,
  FileClock,
  GitBranch,
  Handshake,
  History,
  KeyRound,
  House,
  Laptop,
  Library,
  ListChecks,
  Menu,
  MonitorSmartphone,
  Network,
  Plug,
  Puzzle,
  Rocket,
  Scale,
  ServerCog,
  Settings,
  ShieldCheck,
  ShieldQuestionMark,
  SquareKanban,
  SquareUserRound,
  Users,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useId, useState } from "react";
import { NAV_GROUPS, activeHref, type NavIcon, type NavItem } from "@/lib/nav";
import type { Branding } from "@/lib/branding";
import { DEFAULT_MODE, type Mode, type Theme } from "@/lib/theme";
import { TempaLockup } from "./brand";
import { BrandLogo, PoweredBy } from "./branding";
import { ModeSwitch, ThemePicker } from "./theme-picker";
import { cn } from "./ui";

const ICONS: Record<NavIcon, typeof House> = {
  home: House,
  tree: Network,
  people: Users,
  dashboard: BarChart3,
  work: SquareKanban,
  audit: FileClock,
  fleet: Laptop,
  config: GitBranch,
  library: Library,
  partner: Handshake,
  operator: ServerCog,
  start: Rocket,
  settings: Settings,
  devices: MonitorSmartphone,
  apps: Plug,
  decisions: Scale,
  exceptions: ShieldQuestionMark,
  bell: Bell,
  servers: KeyRound,
  profile: SquareUserRound,
  evidence: ClipboardCheck,
  privacy: EyeOff,
  trails: History,
  guardrails: ShieldCheck,
  context: Cable,
  setup: ListChecks,
  module: Puzzle,
};

/**
 * The lockup with the name of the tenant the viewer works in under it (TEMPA-252), not a fixed company name. A
 * branded client (#676) shows its own logo and display name instead; `poweredBy` puts "Powered by Tempa ·
 * Devleaps" under it, for the phone-width bar, whose column (with Powered by at its foot) is hidden.
 */
export function Brand({
  tenant,
  branding = null,
  poweredBy = false,
}: {
  tenant: string | null;
  branding?: Branding | null;
  poweredBy?: boolean;
}) {
  if (branding) {
    return (
      <Link
        href="/"
        className="flex min-w-0 flex-col gap-1"
        aria-label={`${branding.display_name} home, powered by Tempa`}
      >
        <span className="flex min-w-0 items-center gap-2">
          <BrandLogo branding={branding} className="h-5 max-w-32" />
          <span className="truncate text-sm font-semibold text-fg" title={branding.display_name}>
            {branding.display_name}
          </span>
        </span>
        {poweredBy ? <PoweredBy className="text-[10px]" /> : null}
      </Link>
    );
  }
  return (
    <Link
      href="/"
      className="flex min-w-0 flex-col gap-1.5"
      aria-label={tenant ? `Tempa home, ${tenant}` : "Tempa home"}
    >
      <TempaLockup className="h-4 text-fg" />
      {tenant ? (
        <span className="block max-w-44 truncate text-[11px] leading-tight text-fg-subtle" title={tenant}>
          {tenant}
        </span>
      ) : null}
    </Link>
  );
}

function NavLink({ item, active }: { item: NavItem; active: boolean }) {
  const Icon = ICONS[item.icon];
  return (
    <Link
      href={item.href}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex min-h-10 items-center gap-3 rounded-md px-3 text-sm font-medium transition-colors",
        active
          ? "bg-bg-selected text-fg shadow-[inset_3px_0_0_var(--accent)]"
          : "text-fg-muted hover:bg-bg-inset hover:text-fg",
      )}
    >
      <Icon className="size-4 shrink-0" aria-hidden strokeWidth={1.5} />
      {item.label}
      {/* A module whose licence ended (TEMPA-323): its pages only read. */}
      {item.readOnly ? <span className="ml-auto text-[11px] text-fg-subtle">read-only</span> : null}
      {item.badge ? (
        <span className="ml-auto rounded-full bg-accent px-1.5 text-[11px] font-semibold leading-5 text-on-accent">
          {item.badge}
          <span className="sr-only"> open</span>
        </span>
      ) : null}
    </Link>
  );
}

/**
 * The links of the side menu and the drawer alike: Set up and the Overview, then each group under its own
 * heading (`NAV_GROUPS`: Organisation to Admin, then Me). A group without items is left out. `current` is the href
 * of the page shown.
 */
export function NavLinks({ items, current }: { items: NavItem[]; current: string | null }) {
  const sections = items.filter((item) => !item.group);
  const heading = useId(); // the column and the drawer are on the page together
  return (
    <nav aria-label="Main navigation" className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto p-3">
      {sections.map((item) => (
        <NavLink key={item.href} item={item} active={current === item.href} />
      ))}
      {NAV_GROUPS.map((group) => {
        const inGroup = items.filter((item) => item.group === group.id);
        if (!inGroup.length) return null;
        const id = `${heading}-${group.id}`;
        return (
          <div key={group.id} role="group" aria-labelledby={id} className="mt-4 flex flex-col gap-0.5">
            <p id={id} className="px-3 pb-1 text-[11px] font-semibold uppercase tracking-wide text-fg-subtle">
              {group.label}
            </p>
            {inGroup.map((item) => (
              <NavLink key={item.href} item={item} active={current === item.href} />
            ))}
          </div>
        );
      })}
    </nav>
  );
}

/**
 * The foot of the side menu, in the column and the drawer alike: the theme picker, or for a branded client
 * (#676) "Powered by Tempa · Devleaps" in its place (the brand's colours override the theme, so the picker
 * would do nothing), and under it the dark/light switch.
 */
export function SidebarFooter({
  branded,
  theme,
  mode,
  onTheme,
  onMode,
}: {
  branded: boolean;
  theme: Theme;
  mode: Mode;
  onTheme: (theme: Theme) => void;
  onMode: (mode: Mode) => void;
}) {
  return (
    <div className="flex shrink-0 flex-col gap-2 border-t border-line p-3" data-sidebar-footer="">
      {branded ? <PoweredBy className="min-h-9 px-3" /> : <ThemePicker value={theme} onChange={onTheme} />}
      <ModeSwitch value={mode} onChange={onMode} />
    </div>
  );
}

/**
 * The navigation: only the sections the viewer's roles allow (decided on the server, see lib/nav.ts).
 * A static column from `lg` up, a drawer below it. The theme picker (or a client's Powered by) and the
 * dark/light switch sit at its foot; the links scroll above them when they do not fit.
 */
export function Sidebar({
  items,
  theme,
  mode = DEFAULT_MODE,
  tenant = null,
  branding = null,
}: {
  items: NavItem[];
  theme: Theme;
  mode?: Mode;
  /** The name of the tenant the viewer works in (TEMPA-252); null when /v1/me did not answer. */
  tenant?: string | null;
  /** The tenant's branding (#676): its logo and name instead of Tempa's; null looks as before. */
  branding?: Branding | null;
}) {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  // One current theme and mode for the column and the drawer, which mounts afresh each time it opens.
  const [shown, setShown] = useState<Theme>(theme);
  const [appearance, setAppearance] = useState<Mode>(mode);
  const current = activeHref(pathname, items);

  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const nav = <NavLinks items={items} current={current} />;
  const footer = (
    <SidebarFooter
      branded={branding !== null}
      theme={shown}
      mode={appearance}
      onTheme={setShown}
      onMode={setAppearance}
    />
  );

  return (
    <>
      <div className="flex h-14 items-center gap-3 border-b border-line bg-bg-elev px-4 lg:hidden">
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="Open navigation"
          aria-expanded={open}
          aria-controls="mobile-navigation"
          className="-ml-2 flex size-10 items-center justify-center rounded-md text-fg-muted hover:bg-bg-inset hover:text-fg"
        >
          <Menu className="size-5" aria-hidden strokeWidth={1.5} />
        </button>
        <Brand tenant={tenant} branding={branding} poweredBy />
      </div>

      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-line bg-bg-elev lg:flex">
        <div className="flex h-16 shrink-0 items-center border-b border-line px-5">
          <Brand tenant={tenant} branding={branding} />
        </div>
        {nav}
        {footer}
      </aside>

      {open ? (
        <div className="fixed inset-0 z-40 lg:hidden">
          <button
            type="button"
            aria-label="Close navigation"
            onClick={() => setOpen(false)}
            className="absolute inset-0 bg-overlay"
          />
          <aside
            id="mobile-navigation"
            role="dialog"
            aria-modal="true"
            aria-label="Navigation"
            className="absolute inset-y-0 left-0 flex w-72 max-w-[85vw] flex-col border-r border-line bg-bg-elev"
          >
            <div className="flex h-14 shrink-0 items-center justify-between border-b border-line px-4">
              <Brand tenant={tenant} branding={branding} />
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label="Close navigation"
                className="flex size-10 items-center justify-center rounded-md text-fg-muted hover:bg-bg-inset hover:text-fg"
              >
                <X className="size-5" aria-hidden strokeWidth={1.5} />
              </button>
            </div>
            {nav}
            {footer}
          </aside>
        </div>
      ) : null}
    </>
  );
}
