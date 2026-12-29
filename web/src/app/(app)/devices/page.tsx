import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { FleetTable } from "@/components/fleet-table";
import { NoAccess } from "@/components/no-access";
import { Card, EmptyState, Mono, PageHeader } from "@/components/ui";
import { FLEET_FILTER_LABEL, fleetFilter } from "@/lib/overview";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Devices" };

export default async function FleetPage({
  searchParams,
}: {
  searchParams: Promise<{ node?: string; filter?: string }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "device.read")) {
    return <NoAccess section="The fleet" roles={rolesWith("device.read")} />;
  }
  const sp = await searchParams;
  const node = (sp.node ?? "").trim() || undefined;
  // The overview's stale and behind tiles link here (TEMPA-276): the API filters and counts.
  const filter = fleetFilter(sp.filter);
  const canConfig = hasPermission(me.roles, "config.read");
  const [fleet, versions] = await Promise.all([
    load((api) => api.devices({ node, filter })),
    canConfig ? load((api) => api.configVersions()) : null,
  ]);
  const live = versions && "data" in versions ? versions.data.versions.find((v) => v.live)?.sha : undefined;
  const header = (
    <PageHeader
      eyebrow="Organisation"
      title="Devices"
      description={
        <>
          Computers running the tempa CLI, each with its active logins, whose owner&apos;s default team is in{" "}
          {node ? (
            <>
              <Mono>{node}</Mono> or below (
              <Link href="/devices" className="underline">
                show your whole scope
              </Link>
              )
            </>
          ) : (
            "your scope"
          )}
          : versions, the kind of Claude account of the last session, last heartbeat, and whether they run the
          live config.
          {filter ? (
            <>
              {" "}
              {FLEET_FILTER_LABEL[filter]}{" "}
              <Link
                href={node ? `/devices?${new URLSearchParams({ node })}` : "/devices"}
                className="underline"
              >
                Show all devices
              </Link>
            </>
          ) : null}
        </>
      }
    />
  );
  if ("error" in fleet) {
    return (
      <>
        {header}
        <ApiErrorState error={fleet.error} what={node ? `the fleet of ${node}` : "the fleet"} />
      </>
    );
  }
  const { devices, latest_cli_version, stale_after_seconds } = fleet.data;
  const stale = devices.filter((d) => d.stale).length;
  const outdated = devices.filter((d) => d.update_available).length;
  const inSync = live ? devices.filter((d) => d.profile_version === live).length : null;

  return (
    <>
      {header}
      <div className="mb-4 grid grid-cols-2 gap-4 md:grid-cols-4">
        {[
          ["Devices", String(devices.length)],
          ["Stale", `${stale}`],
          ["CLI update available", `${outdated}`],
          ["On live config", inSync === null ? "—" : `${inSync}`],
        ].map(([k, v]) => (
          <Card key={k}>
            <p className="text-xs text-fg-muted">{k}</p>
            <p className="font-display text-2xl font-semibold tempa-num">{v}</p>
          </Card>
        ))}
      </div>
      <Card
        title="Devices"
        description={`Latest CLI ${latest_cli_version} · stale after ${Math.round(stale_after_seconds / 86400)} days without a heartbeat`}
      >
        {devices.length ? (
          <FleetTable devices={devices} live={live} showInactive={filter !== undefined} />
        ) : (
          <EmptyState title="No devices yet">Developers enrol a device with tempa login.</EmptyState>
        )}
      </Card>
    </>
  );
}
