import { ArrowRight, ChevronRight, FolderGit2, UserRound, Users } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { NoConfigYet } from "@/components/config-home";
import { CoverageMatrix } from "@/components/coverage";
import { FleetTable } from "@/components/fleet-table";
import { LiveExplainPanel, PersonSelect } from "@/components/live-explain";
import { NoAccess } from "@/components/no-access";
import { OverviewTiles } from "@/components/overview-tiles";
import { MembersTable } from "@/components/people-tables";
import { ProfileSections } from "@/components/profile-sections";
import { QueryProvider } from "@/components/query-provider";
import {
  Badge,
  Card,
  EmptyState,
  ExternalLink,
  Mono,
  PageHeader,
  secondaryButtonClass,
} from "@/components/ui";
import { ModeBadge } from "@/components/why";
import { firstDevices } from "@/lib/devices";
import { EDIT_CONFIG_HREF, configHome, configNodeUrl, noLiveConfig } from "@/lib/config-home";
import { canOnTenant } from "@/lib/drafts";
import { configRepo } from "@/lib/env";
import { notDefaultTeamNote } from "@/lib/explain";
import { DEVICES_HREF } from "@/lib/nav";
import { overviewTiles } from "@/lib/overview";
import { canOnPath, hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { hubSections, teamLinks } from "@/lib/team-hub";
import { KIND_LABELS } from "@/lib/tree";
import { MODES, MODE_INFO, modeCounts, pathChain, profileSections, shortSha } from "@/lib/why";

/** The devices the hub lists before it sends the viewer to Devices for the rest. */
const HUB_DEVICES = 20;

type Params = { params: Promise<{ id: string }>; searchParams: Promise<{ user?: string }> };

export async function generateMetadata({ params }: Params): Promise<Metadata> {
  const { id } = await params;
  return { title: decodeURIComponent(id) };
}

export default async function NodePage({ params, searchParams }: Params) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "profile.read")) {
    return <NoAccess section="Effective profiles" roles={rolesWith("profile.read")} />;
  }
  const id = decodeURIComponent((await params).id);
  const user = ((await searchParams).user ?? "").trim();
  const [node, effective, nodes, listing, viewAs] = await Promise.all([
    load((api) => api.node(id)),
    load((api) => api.effective(id, user || undefined)),
    load((api) => api.nodes()),
    // Where the config lives, for the file links (managed: none).
    hasPermission(me.roles, "config.read") ? load((api) => api.drafts()) : null,
    // The people the viewer may view this node as (member.read on it; a 403 just means none).
    hasPermission(me.roles, "member.read") ? load((api) => api.viewAs(id)) : null,
  ]);

  if ("error" in node) {
    return (
      <>
        <PageHeader eyebrow="Node" title={id} />
        <ApiErrorState error={node.error} what={`node ${id}`} />
      </>
    );
  }
  const n = node.data;
  const home = configHome(listing && "data" in listing ? listing.data : null, configRepo());
  const fileHref = configNodeUrl(home, n);
  const visible = "data" in nodes ? nodes.data.nodes : [];
  const linkable = new Set(visible.map((v) => v.id));
  const names = new Map(visible.map((v) => [v.id, v.name]));
  const people = viewAs && "data" in viewAs ? viewAs.data.people : [];
  const path = pathChain(n.path).map((step) => step.id);
  const asNote = user
    ? notDefaultTeamNote(
        people.find((p) => p.email === user.toLowerCase()),
        n.id,
      )
    : null;

  // The team hub (gap audit 5.4 step 6): each part only where the viewer's roles reach this node; the API
  // decides what it holds, and a failed read leaves the part out or says why.
  const hub = hubSections(me.roles, n.path);
  const [overview, members, fleet] = await Promise.all([
    hub.tiles ? load((api) => api.overview({ node: n.id })) : null,
    hub.people ? load((api) => api.members(n.id)) : null,
    hub.devices ? load((api) => api.devices({ node: n.id })) : null,
  ]);
  const tiles = overview && "data" in overview ? overviewTiles(overview.data, n.id) : [];
  const links = teamLinks(me.roles, n.id, n.path);
  const devicesHref = `${DEVICES_HREF}?${new URLSearchParams({ node: n.id })}`;
  const peopleHref = `/people?${new URLSearchParams({ node: n.id })}`;

  return (
    <>
      <nav aria-label="Breadcrumb" className="mb-3">
        <ol className="flex flex-wrap items-center gap-1 text-xs text-fg-muted">
          <li>
            <Link href="/teams" className="hover:text-fg hover:underline">
              Tree
            </Link>
          </li>
          {pathChain(n.path).map((step, i, all) => (
            <li key={step.path} className="flex items-center gap-1">
              <ChevronRight className="size-3" aria-hidden />
              {i === all.length - 1 ? (
                <span aria-current="page" className="text-fg">
                  {names.get(step.id) ?? step.id}
                </span>
              ) : linkable.has(step.id) ? (
                <Link
                  href={`/teams/${encodeURIComponent(step.id)}`}
                  className="hover:text-fg hover:underline"
                >
                  {names.get(step.id) ?? step.id}
                </Link>
              ) : (
                <span>{step.id}</span>
              )}
            </li>
          ))}
        </ol>
      </nav>

      <PageHeader
        eyebrow={KIND_LABELS[n.kind] ?? n.kind}
        title={n.name}
        description={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <Mono>{n.path}</Mono>
            {fileHref ? (
              <ExternalLink href={fileHref}>
                {n.source ? `Edit ${n.source}` : "Find in config repo"}
              </ExternalLink>
            ) : home.managed && canOnTenant(me.roles, "config.edit") ? (
              <Link href={EDIT_CONFIG_HREF} className="underline">
                Change it in a draft
              </Link>
            ) : null}
          </span>
        }
        actions={
          canOnPath(me.roles, "member.read", n.path) ? (
            <Link href={`/people?node=${encodeURIComponent(n.id)}`} className={secondaryButtonClass}>
              <Users className="size-4" aria-hidden />
              People
            </Link>
          ) : null
        }
      />

      <OverviewTiles groups={tiles} />

      {links.length ? (
        <nav
          aria-label="This node elsewhere"
          className="mb-6 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4"
        >
          {links.map((l) => (
            <Link
              key={l.href}
              href={l.href}
              className="group rounded-lg border border-line bg-bg-elev px-4 py-3 transition-colors hover:border-line-strong"
            >
              <span className="flex items-center justify-between text-sm font-medium text-fg">
                {l.label}
                <ArrowRight
                  className="size-4 text-fg-subtle transition-transform group-hover:translate-x-0.5"
                  aria-hidden
                />
              </span>
              <span className="mt-0.5 block text-xs text-fg-muted">{l.note}</span>
            </Link>
          ))}
        </nav>
      ) : null}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card title="Repos" className="lg:col-span-2">
          {n.repos.length ? (
            <ul className="flex flex-col gap-1.5">
              {n.repos.map((r) => (
                <li key={r} className="flex items-center gap-2 text-sm">
                  <FolderGit2 className="size-4 shrink-0 text-fg-subtle" aria-hidden strokeWidth={1.5} />
                  <Mono>{r}</Mono>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-fg-muted">
              No repos map to this node directly. Developers get this profile through their default team.
            </p>
          )}
        </Card>
        <Card
          title="View as"
          description="This node's profile as one of its people gets it: someone with a role here or above, or whose default team it is."
        >
          {people.length ? (
            <form className="flex gap-2" action={`/teams/${encodeURIComponent(n.id)}`}>
              <label htmlFor="as-user" className="sr-only">
                Person
              </label>
              <PersonSelect
                id="as-user"
                name="user"
                people={people}
                path={path}
                defaultValue={user}
                none="Choose a person"
              />
              <button type="submit" className={secondaryButtonClass} aria-label="Show this person's profile">
                <UserRound className="size-4" aria-hidden strokeWidth={1.5} />
              </button>
            </form>
          ) : (
            <p className="text-sm text-fg-muted">
              {viewAs && "data" in viewAs
                ? "Nobody in your part of the tree has a role here or this node as their default team."
                : "Viewing as someone needs a role that may read the people of this node."}
            </p>
          )}
          {viewAs && "data" in viewAs && viewAs.data.truncated ? (
            <p className="mt-2 text-xs text-fg-muted">Showing the first {people.length} people.</p>
          ) : null}
          {asNote ? <p className="mt-2 text-xs text-fg-muted">{asNote}</p> : null}
          {user ? (
            <Link
              href={`/teams/${encodeURIComponent(n.id)}`}
              className="mt-2 inline-block text-xs text-fg-muted hover:underline"
            >
              Back to the node&apos;s own profile
            </Link>
          ) : null}
        </Card>
      </div>

      {members ? (
        <Card
          title="People"
          description="Who holds a role on this node itself. Roles on a parent node apply here too."
          className="mt-4"
        >
          {"error" in members ? (
            <ApiErrorState error={members.error} what={`the people of ${n.id}`} />
          ) : (
            <MembersTable members={members.data.members} assignable={members.data.assignable_roles} />
          )}
          <Link href={peopleHref} className="mt-3 inline-block text-sm underline-offset-2 hover:underline">
            Manage on People
          </Link>
        </Card>
      ) : null}

      {fleet ? (
        <Card
          title="Devices"
          description="Devices running the tempa CLI whose owner's default team is this node or below, and whether they run the config they should."
          className="mt-4"
        >
          {"error" in fleet ? (
            <ApiErrorState error={fleet.error} what={`the devices of ${n.id}`} />
          ) : fleet.data.devices.length ? (
            <>
              <FleetTable devices={firstDevices(fleet.data.devices, HUB_DEVICES)} />
              {fleet.data.devices.length > HUB_DEVICES ? (
                <p className="mt-2 text-xs text-fg-muted">
                  Showing {HUB_DEVICES} of {fleet.data.devices.length} devices.
                </p>
              ) : null}
            </>
          ) : (
            <EmptyState title="No devices yet">Developers enrol a device with tempa login.</EmptyState>
          )}
          <Link href={devicesHref} className="mt-3 inline-block text-sm underline-offset-2 hover:underline">
            Open on Devices
          </Link>
        </Card>
      ) : null}

      <section aria-labelledby="effective-title" className="mt-8">
        <div className="mb-4 flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 id="effective-title" className="font-display text-xl font-semibold">
              Effective profile{user ? <span className="text-fg-muted"> for {user}</span> : null}
            </h2>
            <p className="mt-0.5 text-sm text-fg-muted">
              What a developer working here gets, and for every item the node that set it, its mode and the
              config version. Open an item to see every level that added, removed, overrode or locked it.
            </p>
          </div>
          {"data" in effective ? (
            <Badge title="Config version the profile was resolved from">
              config {shortSha(effective.data.version)}
            </Badge>
          ) : null}
        </div>

        {"error" in effective && noLiveConfig(effective.error) ? (
          <NoConfigYet canEdit={canOnTenant(me.roles, "config.edit")} />
        ) : "error" in effective ? (
          <ApiErrorState
            error={effective.error}
            what={user ? `the profile of ${user} on ${n.id}` : `the profile of ${n.id}`}
          />
        ) : (
          (() => {
            const sections = profileSections(effective.data.profile, effective.data.sources, {
              chains: effective.data.chains,
              ruleSources: effective.data.rule_sources,
            });
            const counts = modeCounts(sections);
            return (
              <>
                <div className="mb-4">
                  {/* Explain calls the API through TanStack Query: it needs the provider (TEMPA-258). */}
                  <QueryProvider>
                    <LiveExplainPanel node={n.id} path={path} people={people} user={user} />
                  </QueryProvider>
                </div>
                <dl className="mb-4 flex flex-wrap gap-x-5 gap-y-2 rounded-lg border border-line bg-bg-elev px-4 py-3 text-sm">
                  {MODES.map((m) => (
                    <div key={m} className="flex items-center gap-2">
                      <dt>
                        <ModeBadge mode={m} />
                      </dt>
                      <dd className="text-fg-muted">
                        <span className="tempa-num font-medium text-fg">{counts[m]}</span> ·{" "}
                        {MODE_INFO[m].description}
                      </dd>
                    </div>
                  ))}
                </dl>
                {effective.data.coverage ? (
                  <div className="mb-4">
                    <CoverageMatrix coverage={effective.data.coverage} />
                  </div>
                ) : null}
                <ProfileSections
                  sections={sections}
                  nodePath={n.path}
                  linkableNodes={[...linkable]}
                  home={home}
                  telemetry={effective.data.profile.telemetry}
                  coverage={effective.data.coverage}
                />
              </>
            );
          })()
        )}
      </section>
    </>
  );
}
