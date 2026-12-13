import { redirect } from "next/navigation";
import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import { ApiErrorState } from "@/components/api-error";
import { PlanNotice } from "@/components/plan-notice";
import { Sidebar } from "@/components/sidebar";
import { Topbar } from "@/components/topbar";
import { TenantBanner } from "@/components/working-in";
import { getSession } from "@/lib/auth";
import { brandAssetUrl, brandAttributes } from "@/lib/branding";
import { getTenantBranding } from "@/lib/branding-server";
import {
  landingFor,
  navFor,
  operatorConsoleShown,
  setupOpen,
  withExceptionBadge,
  withOverviewLink,
  withSetUp,
} from "@/lib/nav";
import { hasPermission, scopesFor } from "@/lib/permissions";
import { getMe, getMyTenants, load } from "@/lib/server-api";
import { CONSOLE_SHELL_ID, consoleViewport } from "@/lib/theme";
import { consoleMode, consoleTheme } from "@/lib/theme-server";
import { currentTenantName, workingIn } from "@/lib/working-in";

export const dynamic = "force-dynamic";

/** The browser bar and native controls follow the viewer's theme and appearance (dark, light or the system's). */
export async function generateViewport(): Promise<Viewport> {
  const [theme, mode] = await Promise.all([consoleTheme(), consoleMode()]);
  return consoleViewport(theme, mode);
}

/** A branded client's favicon (#676); Tempa's own otherwise. */
export async function generateMetadata(): Promise<Metadata> {
  if (!(await getSession())) return {};
  const branding = await getTenantBranding();
  if (!branding?.has_favicon) return {};
  return { icons: { icon: brandAssetUrl(branding.tenant, "favicon", branding.version) } };
}

/** The signed-in shell: navigation limited to what the viewer's roles allow. */
export default async function AppLayout({ children }: { children: ReactNode }) {
  const session = await getSession();
  if (!session) redirect("/login");
  const [me, theme, mode, tenants, branding] = await Promise.all([
    getMe(),
    consoleTheme(),
    consoleMode(),
    getMyTenants(),
    getTenantBranding(),
  ]);
  // A viewer whose / goes to their own landing page (TEMPA-289) gets the Overview linked past that redirect.
  const navItems =
    "data" in me
      ? withOverviewLink(navFor(me.data.roles, operatorConsoleShown(me.data), me.data), landingFor(me.data))
      : [];
  // Platform owners of the whole tenant see when it is over its plan (TEMPA-075); a failed read shows nothing.
  const owner =
    "data" in me && scopesFor(me.data.roles, "tenant.settings").some((path) => !path.includes("."));
  // Approvers see how many exception requests wait for them (TEMPA-278); a failed read shows no badge.
  const approver = "data" in me && hasPermission(me.data.roles, "config.approve");
  // The same owners get Set up first in the menu while the first-run checklist is open; a failed read leaves it out.
  const [tenantSettings, exceptions, onboarding] = await Promise.all([
    owner ? load((api) => api.tenantSettings()) : null,
    approver ? load((api) => api.exceptionRequests("open")) : null,
    owner ? load((api) => api.onboarding()) : null,
  ]);
  const plan = tenantSettings && "data" in tenantSettings ? tenantSettings.data.plan : null;
  const setUp =
    "data" in me && setupOpen(me.data.roles, onboarding && "data" in onboarding ? onboarding.data : null);
  const items = withSetUp(
    withExceptionBadge(navItems, exceptions && "data" in exceptions ? exceptions.data.open : 0),
    setUp,
  );
  // Which tenant this is, in the side menu, and a band on every page while it is not the viewer's own (TEMPA-252).
  const viewer = "data" in me ? me.data : null;
  const working = workingIn(viewer, tenants);
  return (
    // The viewer's own theme and appearance (the picker and switch at the foot of the side menu), set on the server
    // so the first paint is right; a branded client's colours on top (#676), painted the same way. A branded
    // client's side menu has "Powered by Tempa · Devleaps" in the picker's place instead.
    <div
      id={CONSOLE_SHELL_ID}
      data-theme={theme}
      data-mode={mode}
      {...brandAttributes(branding)}
      className="flex min-h-screen flex-col bg-bg text-fg lg:flex-row"
    >
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded-md focus:bg-bg-elev focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      {/* A printed page (the evidence report, TEMPA-134) is the page only, without the console around it. */}
      <div className="contents print:hidden">
        <Sidebar
          items={items}
          theme={theme}
          mode={mode}
          tenant={currentTenantName(viewer, tenants)}
          branding={branding}
        />
      </div>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="contents print:hidden">
          {working ? <TenantBanner working={working} /> : null}
          <Topbar session={session} me={viewer} tenants={tenants} />
        </div>
        <main id="main" className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6 lg:py-8">
          {"error" in me ? (
            <ApiErrorState error={me.error} what="your account" />
          ) : (
            <>
              <PlanNotice status={plan} />
              {children}
            </>
          )}
        </main>
      </div>
    </div>
  );
}
