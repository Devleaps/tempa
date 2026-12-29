/** My devices (TEMPA-277): presentational pieces; the revoke comes in as a callback. */
import Link from "next/link";
import { Fragment } from "react";
import type { MyDevice } from "@/lib/api-types";
import { byActivity } from "@/lib/devices";
import { formatDateTime, relativeTime } from "@/lib/format";
import { harnessLabel } from "@/lib/harness";
import { CLI_LABEL, CONFIG_LABEL, type CheckState, type SetupStatus } from "@/lib/my-devices";
import { GET_STARTED_HREF } from "@/lib/nav";
import { DeviceLoginsRow, InactiveDevices } from "./device-logins";
import { Commands, Inline } from "./get-started-view";
import { Badge, Card, EmptyState, Mono, TableFrame, dangerButtonClass, td, th } from "./ui";

const smallDanger = `${dangerButtonClass} h-8 px-3 text-xs`;
const link = "text-fg underline underline-offset-2 hover:text-accent";

const CLI_TONE = { current: "ok", outdated: "warn", unsupported: "err", unknown: "neutral" } as const;
const CONFIG_TONE = { in_sync: "ok", behind: "warn", unknown: "neutral" } as const;

interface Revoking {
  /** The id of the device being revoked. */
  busy: string | null;
  onRevoke: (device: MyDevice) => void;
}

/**
 * The viewer's own devices, each with its active logins beneath it and Revoke; the ones without an active login
 * in a collapsed group.
 */
export function MyDevicesTable({ devices, ...revoking }: { devices: MyDevice[] } & Revoking) {
  if (!devices.length) {
    return (
      <EmptyState title="No devices yet">
        Install Tempa in your coding harness and log in once; the device shows up here.{" "}
        <Link href={GET_STARTED_HREF} className={link}>
          Get started
        </Link>
      </EmptyState>
    );
  }
  const { active, inactive } = byActivity(devices);
  return (
    <>
      {active.length ? (
        <DeviceRows label="My devices" devices={active} {...revoking} />
      ) : (
        <p className="text-sm text-fg-muted">No active devices.</p>
      )}
      <InactiveDevices count={inactive.length}>
        <DeviceRows label="My inactive devices" devices={inactive} {...revoking} />
      </InactiveDevices>
    </>
  );
}

const COLUMNS = 6;

function DeviceRows({ label, devices, busy, onRevoke }: { label: string; devices: MyDevice[] } & Revoking) {
  return (
    <TableFrame label={label}>
      <thead>
        <tr>
          <th className={th}>Device</th>
          <th className={th}>Harness</th>
          <th className={th}>CLI</th>
          <th className={th}>Config</th>
          <th className={th}>Last seen</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {devices.map((d) => (
          <Fragment key={d.id}>
            <tr>
              <td className={`${td} break-all`}>
                <p className="text-sm font-medium text-fg">{d.name ?? "unnamed"}</p>
                {d.os ? <p className="text-xs text-fg-muted">{d.os}</p> : null}
              </td>
              <td className={td}>
                {d.harness ? (
                  <>
                    {harnessLabel(d.harness)}
                    {d.harness_version ? (
                      <Mono className="block text-xs text-fg-muted">{d.harness_version}</Mono>
                    ) : null}
                  </>
                ) : (
                  <span className="text-fg-subtle">not reported</span>
                )}
              </td>
              <td className={td}>
                <Mono>{d.cli_version ?? "—"}</Mono>{" "}
                {d.cli_status === "current" || d.cli_status === "unknown" ? null : (
                  <Badge tone={CLI_TONE[d.cli_status]}>{CLI_LABEL[d.cli_status]}</Badge>
                )}
              </td>
              <td className={td}>
                <Badge tone={CONFIG_TONE[d.config]}>{CONFIG_LABEL[d.config]}</Badge>
              </td>
              <td className={`${td} whitespace-nowrap`}>
                {d.last_seen_at ? (
                  <time dateTime={d.last_seen_at} title={formatDateTime(d.last_seen_at)}>
                    {relativeTime(d.last_seen_at)}
                  </time>
                ) : (
                  <span className="text-fg-subtle">never</span>
                )}
                {d.stale && d.last_seen_at ? (
                  <span className="ml-1">
                    <Badge tone="neutral" title="No heartbeat for a while">
                      stale
                    </Badge>
                  </span>
                ) : null}
              </td>
              <td className={`${td} text-right`}>
                <button
                  type="button"
                  className={smallDanger}
                  disabled={busy === d.id}
                  onClick={() => onRevoke(d)}
                  aria-label={`Revoke ${d.name ?? "unnamed device"}`}
                >
                  Revoke
                </button>
              </td>
            </tr>
            <DeviceLoginsRow device={d} columns={COLUMNS} />
          </Fragment>
        ))}
      </tbody>
    </TableFrame>
  );
}

const MARK: Record<CheckState, { tone: "ok" | "warn" | "neutral"; text: string }> = {
  ok: { tone: "ok", text: "done" },
  warn: { tone: "warn", text: "needs you" },
  todo: { tone: "neutral", text: "to do" },
  unknown: { tone: "neutral", text: "not yet" },
};

/** The developer overview's setup status (TEMPA-277): enrolled, in sync and CLI, then the next step. */
export function SetupStatusCard({ status }: { status: SetupStatus }) {
  const { next } = status;
  return (
    <Card title="Your setup" description="Whether Tempa runs on your devices, from what they last reported.">
      <ul aria-label="Setup checks" className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {status.checks.map((check) => (
          <li key={check.label} className="rounded-md border border-line px-3 py-2">
            <p className="flex items-center justify-between gap-2 text-sm font-medium text-fg">
              {check.label} <Badge tone={MARK[check.state].tone}>{MARK[check.state].text}</Badge>
            </p>
            <p className="mt-0.5 text-xs text-fg-muted">{check.detail}</p>
          </li>
        ))}
      </ul>
      <section aria-labelledby="next-step" className="mt-4">
        <h3 id="next-step" className="text-sm font-semibold text-fg">
          Next: {next.title}
        </h3>
        <p className="mt-1 text-sm text-fg-muted">
          <Inline text={next.body} />
        </p>
        {next.command ? <Commands lines={[next.command]} label={next.title} /> : null}
        <p className="mt-2 text-sm">
          <Link href={next.href} className={link}>
            {next.link}
          </Link>
        </p>
      </section>
    </Card>
  );
}
