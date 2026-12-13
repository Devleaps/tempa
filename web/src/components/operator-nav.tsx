import Link from "next/link";
import { moduleLinks, type ModuleLink, type ModuleSlots } from "@/lib/module-slots";
import type { Installation } from "@/lib/nav";
import { cn, inputClass, secondaryButtonClass } from "./ui";

/** The core's console tabs; a module adds its own after them (its `operatorLinks` slot, docs/modules.md). */
export const OPERATOR_LINKS: readonly ModuleLink[] = [
  { href: "/operator", label: "Tenants" },
  { href: "/operator/health", label: "Health" },
  { href: "/operator/mcp-clients", label: "MCP clients" },
  { href: "/operator/incidents", label: "Incidents" }, // the status page's incidents (TEMPA-131)
];

/** The console's tabs this installation has: the core's, then the modules' it has the features for. */
export function operatorLinks(installation: Installation, slots?: readonly ModuleSlots[]): ModuleLink[] {
  return [...OPERATOR_LINKS, ...moduleLinks("operatorLinks", installation, slots)];
}

/** The operator console's pages (TEMPA-057; MCP clients, TEMPA-099), and the modules' tabs. */
export function OperatorNav({
  current,
  installation,
  query = "",
}: {
  /** The tab of the page, or null on a page that is none (a tenant's page). */
  current: string | null;
  /** What the installation runs (`GET /v1/me`): a module's tabs only where it has their features. */
  installation: Installation;
  /** The search box's text, on the search page (TEMPA-282). */
  query?: string;
}) {
  return (
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
      <OperatorLinks current={current} installation={installation} />
      <OperatorSearchBox query={query} />
    </div>
  );
}

/**
 * One box for tenants (id, name), people (e-mail) and devices (name, id) across the installation (TEMPA-282):
 * a plain GET form to `/operator/search`, which tempa-api records in the operators' audit log.
 */
export function OperatorSearchBox({ query = "" }: { query?: string }) {
  return (
    <form role="search" action="/operator/search" className="flex w-full gap-2 sm:w-auto">
      <label htmlFor="operator-search" className="sr-only">
        Search tenants, people and devices
      </label>
      <input
        id="operator-search"
        name="q"
        type="search"
        required
        minLength={2}
        maxLength={200}
        defaultValue={query}
        placeholder="Tenant, e-mail or device"
        className={cn(inputClass, "sm:w-64")}
      />
      <button type="submit" className={secondaryButtonClass}>
        Search
      </button>
    </form>
  );
}

function OperatorLinks({ current, installation }: { current: string | null; installation: Installation }) {
  return (
    <nav aria-label="Operator console" className="flex flex-wrap gap-2">
      {operatorLinks(installation).map((link) => (
        <Link
          key={link.href}
          href={link.href}
          aria-current={current === link.href ? "page" : undefined}
          className={cn(
            "rounded-full border px-3 py-1 text-sm",
            current === link.href
              ? "border-accent bg-accent text-on-accent"
              : "border-line bg-bg-elev text-fg-muted hover:text-fg",
          )}
        >
          {link.label}
        </Link>
      ))}
    </nav>
  );
}

/**
 * A deep link into the console by someone who is not an operator: said plainly, before any call. One of the
 * operators whose sign-in did not prove MFA (`reason`, TEMPA-173) is told so, with a way to sign in again.
 */
export function NotOperator({ reason }: { reason?: string | null | undefined }) {
  if (reason) {
    return (
      <div role="status" className="rounded-lg border border-line bg-bg-elev px-5 py-6">
        <p className="font-medium text-fg">Sign in again with your second factor</p>
        <p className="mt-1 text-sm text-fg-muted">{reason}</p>
        <form action="/api/auth/logout" method="post" className="mt-4">
          <button
            type="submit"
            className="rounded-md border border-line px-3 py-1.5 text-sm text-fg hover:bg-bg focus-visible:outline-2"
          >
            Sign out
          </button>
        </form>
      </div>
    );
  }
  return (
    <div role="status" className="rounded-lg border border-line bg-bg-elev px-5 py-6">
      <p className="font-medium text-fg">For the installation&apos;s operators</p>
      <p className="mt-1 text-sm text-fg-muted">
        The operator console is for the people who run this Tempa installation (<code>TEMPA_OPERATORS</code>),
        signed in through the installation&apos;s own Entra directory.
      </p>
    </div>
  );
}
