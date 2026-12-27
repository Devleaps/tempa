/** The devices running the CLI with their sync state: the Devices page and a team's hub list them alike. */
import Link from "next/link";
import { Fragment } from "react";
import type { Device } from "@/lib/api-types";
import { byActivity } from "@/lib/devices";
import { formatDateTime, relativeTime } from "@/lib/format";
import { harnessVersionLabel } from "@/lib/harness";
import { ACCOUNT_KIND_LABEL } from "@/lib/kpi";
import { shortSha } from "@/lib/why";
import { DeviceLoginsRow, InactiveDevices } from "./device-logins";
import { Badge, Mono, TableFrame, td, th } from "./ui";

/**
 * One row per device with its active logins beneath it; the devices without one in a collapsed group, which
 * `showInactive` opens (a page filtered on them). `live`: the live config's version, for an API that does not
 * say per device whether it is behind.
 */
export function FleetTable({
  devices,
  live,
  showInactive,
}: {
  devices: Device[];
  live?: string;
  showInactive?: boolean;
}) {
  const { active, inactive } = byActivity(devices);
  return (
    <>
      {active.length ? (
        <DeviceRows label="Devices" devices={active} live={live} />
      ) : (
        <p className="text-sm text-fg-muted">No active devices.</p>
      )}
      <InactiveDevices count={inactive.length} open={showInactive}>
        <DeviceRows label="Inactive devices" devices={inactive} live={live} />
      </InactiveDevices>
    </>
  );
}

const COLUMNS = 8;

function DeviceRows({ label, devices, live }: { label: string; devices: Device[]; live?: string }) {
  return (
    <TableFrame label={label}>
      <thead>
        <tr>
          <th className={th}>User</th>
          <th className={th}>Device</th>
          <th className={th}>Team</th>
          <th className={th}>CLI</th>
          <th className={th}>Harness</th>
          <th className={th}>Config</th>
          <th className={th}>Claude account</th>
          <th className={th}>Last seen</th>
        </tr>
      </thead>
      <tbody>
        {devices.map((d) => (
          <Fragment key={d.id}>
            <tr>
              <td className={`${td} break-all`}>
                <Mono>{d.user}</Mono>
                {d.demo ? (
                  <>
                    {" "}
                    <Badge tone="neutral">demo</Badge>
                  </>
                ) : null}
              </td>
              <td className={td}>
                {d.name ?? <span className="text-fg-subtle">unnamed</span>}
                {d.os ? <span className="block text-xs text-fg-muted">{d.os}</span> : null}
              </td>
              <td className={td}>
                <Link
                  href={`/teams/${encodeURIComponent(d.node)}`}
                  className="font-mono text-[12.5px] hover:underline"
                >
                  {d.node}
                </Link>
              </td>
              <td className={td}>
                <Mono>{d.cli_version ?? "—"}</Mono>
                {d.update_available ? (
                  <span className="ml-1">
                    <Badge tone="warn">update</Badge>
                  </span>
                ) : null}
              </td>
              <td className={td}>
                <span title={d.harness ?? undefined}>
                  {harnessVersionLabel(d.harness, d.harness_version)}
                </span>
              </td>
              <td className={td}>
                <Mono>{shortSha(d.profile_version)}</Mono>
                {(
                  d.config ? d.config === "behind" : live && d.profile_version && d.profile_version !== live
                ) ? (
                  <span className="ml-1">
                    <Badge tone="warn">behind</Badge>
                  </span>
                ) : null}
              </td>
              <td className={td}>
                {d.account_kind ? (
                  <span title={d.account_signal ? `Based on: ${d.account_signal}` : undefined}>
                    {ACCOUNT_KIND_LABEL[d.account_kind] ?? d.account_kind}
                  </span>
                ) : (
                  <span className="text-fg-subtle">not reported</span>
                )}
                {d.training_attested_at ? (
                  <span className="block text-xs text-fg-muted">
                    training off, attested{" "}
                    <time dateTime={d.training_attested_at} title={formatDateTime(d.training_attested_at)}>
                      {relativeTime(d.training_attested_at)}
                    </time>
                  </span>
                ) : null}
              </td>
              <td className={`${td} whitespace-nowrap`}>
                <time dateTime={d.last_seen_at ?? undefined} title={formatDateTime(d.last_seen_at)}>
                  {relativeTime(d.last_seen_at)}
                </time>
                {d.stale ? (
                  <span className="ml-1">
                    <Badge tone="err">stale</Badge>
                  </span>
                ) : null}
              </td>
            </tr>
            <DeviceLoginsRow device={d} columns={COLUMNS} />
          </Fragment>
        ))}
      </tbody>
    </TableFrame>
  );
}
