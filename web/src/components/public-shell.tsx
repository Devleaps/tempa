import { Github, Menu } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import type { Action } from "@/lib/home";
import { trustPages } from "@/lib/module-slots";
import { PRODUCT, PUBLIC_NAV, contactLabel, contactUrl, sourceUrl } from "@/lib/product";
import { TempaLockup } from "./brand";
import { buttonClass, cn, secondaryButtonClass } from "./ui";

/**
 * The frame of every public page (TEMPA-101): a header with the logo, the public navigation, sign-in and the
 * call to action (a disclosure menu below `md`, no script needed), the page, and a footer. Server-rendered.
 */

const navLink = "text-sm text-fg-muted underline-offset-4 hover:text-fg hover:underline";

/** A call to action: a page of this site through `Link`, the contact URL (https or mailto) as a plain link. */
export function ActionLink({
  action,
  variant = "primary",
  className,
}: {
  action: Action;
  variant?: "primary" | "secondary";
  className?: string;
}) {
  const classes = cn(variant === "primary" ? buttonClass : secondaryButtonClass, className);
  return action.external ? (
    <a href={action.href} className={classes}>
      {action.label}
    </a>
  ) : (
    <Link href={action.href} className={classes}>
      {action.label}
    </Link>
  );
}

function NavLinks({ current, className }: { current?: string; className?: string }) {
  return (
    <ul className={className}>
      {PUBLIC_NAV.map((item) => (
        <li key={item.href}>
          <Link
            href={item.href}
            aria-current={item.href === current ? "page" : undefined}
            className={cn(navLink, item.href === current && "text-fg")}
          >
            {item.label}
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** The open-source repository, only while `TEMPA_WEB_SOURCE_URL` is set (see `sourceUrl`). */
function SourceLink({ href }: { href: string | null }) {
  if (!href) return null;
  return (
    <a href={href} className={cn(navLink, "inline-flex items-center gap-1.5")}>
      <Github className="size-4" aria-hidden />
      GitHub
    </a>
  );
}

export function PublicHeader({ action, current }: { action: Action; current?: string }) {
  const source = sourceUrl();
  return (
    // The design system's floating pill, sticky at the top.
    <header className="sticky top-0 z-30 px-4 pt-3.5">
      <div className="mx-auto flex h-14 w-full max-w-6xl items-center justify-between gap-4 rounded-full border border-line bg-bg-elev/90 pr-2 pl-5 backdrop-blur">
        <Link href="/" aria-label={`${PRODUCT.name} home`} className="shrink-0">
          <TempaLockup className="h-5 text-fg" />
        </Link>
        <nav aria-label="Main" className="hidden md:block">
          <NavLinks current={current} className="flex items-center gap-6" />
        </nav>
        <div className="hidden items-center gap-4 md:flex">
          <SourceLink href={source} />
          <Link href="/login" className={navLink}>
            Sign in
          </Link>
          <ActionLink action={action} />
        </div>
        <details className="relative md:hidden">
          <summary className="flex h-9 items-center gap-2 rounded-md border border-line px-3 text-sm text-fg">
            <Menu className="size-4" aria-hidden />
            Menu
          </summary>
          <nav
            aria-label="Main"
            className="absolute right-0 z-20 mt-2 flex w-60 flex-col gap-3 rounded-lg border border-line bg-bg-elev p-4"
          >
            <NavLinks current={current} className="flex flex-col gap-3" />
            <SourceLink href={source} />
            <Link href="/login" className={navLink}>
              Sign in
            </Link>
            <ActionLink action={action} className="w-full" />
          </nav>
        </details>
      </div>
    </header>
  );
}

export function PublicFooter() {
  const contact = contactUrl();
  return (
    <footer className="border-t border-line">
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-6 px-4 py-10 md:flex-row md:items-start md:justify-between">
        <div className="max-w-md">
          <TempaLockup className="h-4 text-fg" />
          <p className="mt-3 text-sm text-fg-muted">
            {PRODUCT.fullName}. {PRODUCT.promise}
          </p>
          <p className="mt-4 text-sm">
            <a href={contact} className={navLink}>
              {contactLabel(contact)}
            </a>
          </p>
        </div>
        <nav aria-label="Footer">
          <ul className="flex flex-wrap gap-x-6 gap-y-3">
            {PUBLIC_NAV.map((item) => (
              <li key={item.href}>
                <Link href={item.href} className={navLink}>
                  {item.label}
                </Link>
              </li>
            ))}
            {/* The core's trust pages, then the modules' (the slot `trustPages`). */}
            {trustPages().map((item) => (
              <li key={item.href}>
                <Link href={item.href} className={navLink}>
                  {item.label}
                </Link>
              </li>
            ))}
            <li>
              <Link href="/contact" className={navLink}>
                Contact
              </Link>
            </li>
            <li>
              <Link href="/login" className={navLink}>
                Sign in
              </Link>
            </li>
          </ul>
        </nav>
      </div>
      <p className="mx-auto w-full max-w-6xl px-4 pb-8 text-xs text-fg-subtle">
        © {new Date().getFullYear()} {PRODUCT.maker}
      </p>
    </footer>
  );
}

/** A public page: skip link, header, the page as `main`, footer. */
export function PublicPage({
  action,
  current,
  children,
}: {
  action: Action;
  current?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex min-h-screen flex-col">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded-md focus:bg-bg-elev focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      <PublicHeader action={action} current={current} />
      <main id="main" className="flex-1">
        {children}
      </main>
      <PublicFooter />
    </div>
  );
}
