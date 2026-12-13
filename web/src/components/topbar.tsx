import { ChevronDown, CircleUserRound, KeyRound, LogOut, Plug } from "lucide-react";
import Link from "next/link";
import type { Me, MyTenants } from "@/lib/api-types";
import { MY_CONNECTIONS_HREF } from "@/lib/nav";
import type { Session } from "@/lib/session";
import { TenantSwitcher } from "./tenant-switcher";
import { Badge } from "./ui";

/** The viewer's own logins: the ways they sign in, and adding one. */
const MY_LOGINS_HREF = "/settings/logins";

/**
 * The name and e-mail address in the header. An e-mail sign-in has no name, so its name is the address:
 * then the address shows once, not twice.
 */
export function signedInAs(session: Session, me: Me | null): { name: string; email: string | null } {
  const name = me?.name ?? session.name;
  const email = me?.email ?? session.email;
  return { name, email: name.trim().toLowerCase() === email.trim().toLowerCase() ? null : email };
}

export function Topbar({
  session,
  me,
  tenants,
}: {
  session: Session;
  me: Me | null;
  /** The person's tenants, for the switcher (TEMPA-066); null when the API cannot say. */
  tenants?: MyTenants | null;
}) {
  const who = signedInAs(session, me);
  return (
    <header className="flex h-14 shrink-0 items-center justify-end gap-3 border-b border-line bg-bg-elev px-4 sm:px-6 lg:h-16">
      {tenants ? <TenantSwitcher tenants={tenants.tenants} current={tenants.current} /> : null}
      {!tenants && session.tenant ? (
        // The chosen tenant no longer answers (membership removed?): offer the way back.
        <form action="/api/tenant" method="post">
          <button type="submit" className="h-9 rounded-md border border-line px-2 text-sm text-fg-muted">
            Back to your own tenant
          </button>
        </form>
      ) : null}
      {session.via === "dev" ? (
        <Badge tone="warn" title="Signed in with TEMPA_WEB_DEV_TOKEN (local development only)">
          dev sign-in
        </Badge>
      ) : null}
      <AccountMenu name={who.name} email={who.email} />
    </header>
  );
}

const MENU_ITEM =
  "flex min-h-10 w-full items-center gap-3 rounded-md px-3 text-left text-sm text-fg-muted transition-colors hover:bg-bg-inset hover:text-fg";

/**
 * The account menu (#620): the viewer's name opens it, and every entry says what it is, with its icon beside
 * the words rather than in place of them. A native disclosure, so it works without JavaScript and by keyboard.
 */
export function AccountMenu({ name, email }: { name: string; email: string | null }) {
  return (
    <details className="group relative min-w-0">
      <summary className="flex min-h-10 min-w-0 cursor-pointer list-none items-center gap-2 rounded-md px-2 hover:bg-bg-inset [&::-webkit-details-marker]:hidden">
        <CircleUserRound className="size-5 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.5} />
        <span className="min-w-0 text-right leading-tight">
          <span className="block truncate text-sm font-medium text-fg">{name}</span>
          {email ? <span className="block truncate font-mono text-[11px] text-fg-muted">{email}</span> : null}
        </span>
        <span className="hidden text-sm text-fg-muted sm:inline">Account</span>
        <ChevronDown
          className="size-4 shrink-0 text-fg-muted transition-transform group-open:rotate-180"
          aria-hidden
          strokeWidth={1.5}
        />
      </summary>
      <div className="absolute right-0 z-30 mt-1 flex w-56 flex-col gap-0.5 rounded-lg border border-line bg-bg-elev p-1.5 shadow-lg">
        <Link href={MY_LOGINS_HREF} className={MENU_ITEM}>
          <KeyRound className="size-4 shrink-0" aria-hidden strokeWidth={1.5} />
          Your logins
        </Link>
        <Link href={MY_CONNECTIONS_HREF} className={MENU_ITEM}>
          <Plug className="size-4 shrink-0" aria-hidden strokeWidth={1.5} />
          Connected apps
        </Link>
        <form action="/api/auth/logout" method="post" className="border-t border-line pt-0.5">
          <button type="submit" className={MENU_ITEM}>
            <LogOut className="size-4 shrink-0" aria-hidden strokeWidth={1.5} />
            Sign out
          </button>
        </form>
      </div>
    </details>
  );
}
