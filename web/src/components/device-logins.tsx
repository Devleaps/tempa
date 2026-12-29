/** What the device tables share: a device's active logins beneath it, and the devices that have none. */
import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import type { Device, DeviceLogin } from "@/lib/api-types";
import { activeLogins } from "@/lib/devices";
import { formatDateTime, relativeTime } from "@/lib/format";
import { harnessVersionLabel } from "@/lib/harness";

function Login({ login }: { login: DeviceLogin }) {
  return (
    <li>
      Logged in{" "}
      <time dateTime={login.created_at} title={formatDateTime(login.created_at)}>
        {relativeTime(login.created_at)}
      </time>
      , last seen{" "}
      <time dateTime={login.last_seen_at ?? undefined} title={formatDateTime(login.last_seen_at)}>
        {relativeTime(login.last_seen_at)}
      </time>
      {login.harness ? ` in ${harnessVersionLabel(login.harness, login.harness_version)}` : null}
    </li>
  );
}

/** A row beneath the device's own with its active logins; nothing for a device without any (or an older API). */
export function DeviceLoginsRow({ device, columns }: { device: Device; columns: number }) {
  const logins = activeLogins(device);
  if (!logins.length) return null;
  return (
    <tr>
      <td colSpan={columns} className="border-b border-line pb-2 pl-4 text-xs text-fg-muted">
        <ul aria-label={`Active logins on ${device.name ?? "unnamed device"}`} className="space-y-0.5">
          {logins.map((login) => (
            <Login key={login.id} login={login} />
          ))}
        </ul>
      </td>
    </tr>
  );
}

/** The devices without an active login: collapsed, unless the page was asked for them (`open`). */
export function InactiveDevices({
  count,
  open = false,
  children,
}: {
  count: number;
  open?: boolean;
  children: ReactNode;
}) {
  if (!count) return null;
  return (
    <details open={open} className="mt-4">
      <summary className="flex items-center gap-1 text-sm font-medium text-fg">
        <ChevronRight className="tempa-chevron size-4 text-fg-muted" aria-hidden />
        {`Inactive (${count})`}
      </summary>
      <p className="mb-2 mt-1 text-xs text-fg-muted">
        Not seen for a while. A device returns to the list above when Tempa is used on it again.
      </p>
      {children}
    </details>
  );
}
