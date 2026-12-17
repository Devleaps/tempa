import { ArrowRight } from "lucide-react";
import Link from "next/link";
import { redirect } from "next/navigation";
import { NoConfigYet } from "@/components/config-home";
import { SetupStatusCard } from "@/components/my-device-tables";
import { OnboardingChecklist } from "@/components/onboarding-checklist";
import { OverviewTiles } from "@/components/overview-tiles";
import { QueryProvider } from "@/components/query-provider";
import { Badge, Card, Mono, PageHeader, TableFrame, td, th } from "@/components/ui";
import { TenantSwitchError } from "@/components/working-in";
import { canOnTenant } from "@/lib/drafts";
import { formatDateTime } from "@/lib/format";
import {
  GET_STARTED_HREF,
  NAV_ITEMS,
  isAdmin,
  moduleItemsFor,
  navFor,
  operatorConsoleShown,
  rootRedirect,
} from "@/lib/nav";
import { setupStatus } from "@/lib/my-devices";
import { seesOnboarding } from "@/lib/onboarding";
import { BLURBS, defaultTeamNote, overviewTiles, seesTiles } from "@/lib/overview";
import { ROLE_LABELS, hasPermission } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { shortSha } from "@/lib/why";
import { tenantErrorText } from "@/lib/working-in";

export default async function OverviewPage({
  searchParams,
}: {
  searchParams: Promise<{ view?: string | string[]; tenant_error?: string | string[] }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  const params = await searchParams;
  // Why the last tenant switch failed (TEMPA-252): shown here, so the redirect to a landing page waits for it.
  const switchError = tenantErrorText(params.tenant_error);
  // The landing page per role (TEMPA-289): only / redirects, and the nav's Overview link skips it.
  const landing = rootRedirect(me, switchError ? "overview" : params.view);
  if (landing) redirect(landing);

  if (!isAdmin(me.roles)) {
    // The setup status with the next step (TEMPA-277); without it, the way in.
    // With the MCP servers still to sign in to (TEMPA-283); without that answer the step is left out.
    const [devices, signIns] = await Promise.all([
      load((api) => api.myDevices()),
      load((api) => api.mySignIns()),
    ]);
    // What a module gives a role the core has no admin page for (a menu item), each with its own card.
    const moduleItems = moduleItemsFor(me.roles, me);
    return (
      <>
        <PageHeader eyebrow="Overview" title={`Hello, ${me.name ?? me.email}`} />
        <TenantSwitchError text={switchError} />
        {"data" in devices ? (
          <SetupStatusCard
            status={setupStatus(devices.data, "data" in signIns ? signIns.data.connections : [])}
          />
        ) : (
          <Card title="Get started">
            <p className="text-sm text-fg-muted">
              As a developer you get your company&apos;s standards, skills and guardrails in your own coding
              agent: install the Tempa plugin for the harness you use and log in once.{" "}
              <Link href={GET_STARTED_HREF} className="text-fg underline-offset-2 hover:underline">
                Install Tempa in your harness
              </Link>
            </p>
          </Card>
        )}
        {/* A module's pages or the installation (an operator, TEMPA-289) are what such a viewer administers. */}
        {moduleItems.length || operatorConsoleShown(me) ? null : (
          <Card title="Nothing to administer here" className="mt-4">
            <p className="text-sm text-fg-muted">
              Your roles give you no admin access in Tempa. If you should administer it, ask a platform owner
              of your organisation for a role.
            </p>
          </Card>
        )}
        <Card title="Your work" className="mt-4">
          <p className="text-sm text-fg-muted">
            The issues you work on and what you delivered, as the work board sees it.{" "}
            <Link href="/insights/work" className="text-fg underline-offset-2 hover:underline">
              Open your work board
            </Link>
          </p>
        </Card>
        {moduleItems.map((item) => (
          <Card key={item.href} title={item.label} className="mt-4">
            <p className="text-sm text-fg-muted">
              <Link href={item.href} className="text-fg underline-offset-2 hover:underline">
                Open {item.label}
              </Link>
            </p>
          </Card>
        ))}
        {operatorConsoleShown(me) ? (
          <Card title="Operator console" className="mt-4">
            <p className="text-sm text-fg-muted">
              You run this installation: its tenants, their support view and its health.{" "}
              <Link href="/operator" className="text-fg underline-offset-2 hover:underline">
                Open the operator console
              </Link>
            </p>
          </Card>
        ) : null}
      </>
    );
  }

  const [nodes, versions, onboarding, overview] = await Promise.all([
    hasPermission(me.roles, "tree.read") ? load((api) => api.nodes()) : null,
    hasPermission(me.roles, "config.read") ? load((api) => api.configVersions()) : null,
    // The first-run checklist (TEMPA-106, TEMPA-255): the tenant's platform owners; a failed read shows nothing.
    seesOnboarding(me.roles) ? load((api) => api.onboarding()) : null,
    // What needs attention, per role (TEMPA-276); a failed read shows no tiles, the rest of the page stays.
    seesTiles(me.roles) ? load((api) => api.overview()) : null,
  ]);
  const live = versions && "data" in versions ? versions.data.versions.find((v) => v.live) : undefined;
  const checklistOpen = onboarding !== null && "data" in onboarding && !onboarding.data.dismissed;
  // A tenant that never published: say what to do instead of empty numbers. The open checklist says it in its
  // "Make the baseline your own" step (TEMPA-255), so the separate box is only for everyone else.
  const noConfigYet = versions !== null && "data" in versions && !live && !checklistOpen;
  const sections = navFor(me.roles, operatorConsoleShown(me), me).filter(
    (i) => i.href !== "/" && i.group !== "me",
  );

  return (
    <>
      <PageHeader
        eyebrow="Overview"
        title={`Hello, ${me.name ?? me.email}`}
        description="Tempa pushes standards, skills, policies and MCP endpoints into every developer's harness from the tenant's config. Change the config on the Config page: in a draft there, or by pull request when it comes from a Git repo."
      />
      <TenantSwitchError text={switchError} />

      {onboarding && "data" in onboarding ? (
        <QueryProvider>
          <OnboardingChecklist initial={onboarding.data} />
        </QueryProvider>
      ) : null}

      {noConfigYet ? (
        <div className="mb-6">
          <NoConfigYet canEdit={canOnTenant(me.roles, "config.edit")} />
        </div>
      ) : null}

      {overview && "data" in overview ? <OverviewTiles groups={overviewTiles(overview.data)} /> : null}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Card title="Your scope">
          <p className="font-display text-3xl font-semibold tempa-num">
            {nodes && "data" in nodes ? nodes.data.nodes.length : "—"}
          </p>
          <p className="text-sm text-fg-muted">nodes you can see</p>
        </Card>
        <Card title="Live config">
          <p className="font-display text-3xl font-semibold break-all">{live ? shortSha(live.sha) : "—"}</p>
          <p className="text-sm text-fg-muted">
            {live
              ? `published ${formatDateTime(live.published_at)}`
              : "no version live, or not in your roles"}
          </p>
        </Card>
        <Card title="Default team">
          <p className="font-display text-3xl font-semibold">{me.default_node ?? "—"}</p>
          <p className="text-sm text-fg-muted">{defaultTeamNote(me.default_node, me.login?.provider)}</p>
        </Card>
      </div>

      <div className="mt-6 grid grid-cols-1 gap-4 lg:grid-cols-5">
        <Card
          title="Your roles"
          description="Each applies to its node and everything below it."
          className="lg:col-span-3"
        >
          <TableFrame label="Your roles">
            <thead>
              <tr>
                <th className={th}>Role</th>
                <th className={th}>Node</th>
                <th className={th}>Path</th>
              </tr>
            </thead>
            <tbody>
              {me.roles.map((r) => (
                <tr key={`${r.path}-${r.role}`}>
                  <td className={td}>
                    <Badge tone={r.role === "platform_owner" ? "strong" : "neutral"}>
                      {ROLE_LABELS[r.role] ?? r.role}
                    </Badge>
                  </td>
                  <td className={td}>
                    {hasPermission(me.roles, "profile.read") ? (
                      <Link
                        href={`/teams/${encodeURIComponent(r.node)}`}
                        className="font-mono text-[12.5px] hover:underline"
                      >
                        {r.node}
                      </Link>
                    ) : (
                      <Mono>{r.node}</Mono>
                    )}
                  </td>
                  <td className={`${td} text-fg-muted`}>
                    <Mono>{r.path}</Mono>
                  </td>
                </tr>
              ))}
            </tbody>
          </TableFrame>
        </Card>

        <nav aria-label="Sections" className="flex flex-col gap-2 lg:col-span-2">
          {sections.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className="group rounded-lg border border-line bg-bg-elev px-4 py-3 transition-colors hover:border-line-strong"
            >
              <span className="flex items-center justify-between text-sm font-medium text-fg">
                {item.label}
                <ArrowRight
                  className="size-4 text-fg-subtle transition-transform group-hover:translate-x-0.5"
                  aria-hidden
                />
              </span>
              <span className="mt-0.5 block text-xs text-fg-muted">{BLURBS[item.href] ?? ""}</span>
            </Link>
          ))}
          {sections.length < NAV_ITEMS.length - 1 ? (
            <p className="px-1 text-xs text-fg-subtle">Sections your roles do not include are not shown.</p>
          ) : null}
        </nav>
      </div>
    </>
  );
}
