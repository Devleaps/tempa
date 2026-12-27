import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { MyDevice, MyDeviceList } from "@/lib/api-types";
import { setupStatus } from "@/lib/my-devices";
import { allowedPath } from "@/lib/nav";
import { MyDevicesTable, SetupStatusCard } from "./my-device-tables";

const laptop: MyDevice = {
  id: "d1",
  name: "laptop",
  user: "dev@example.com",
  node: "team-data",
  os: "darwin",
  cli_version: "0.4.0",
  harness: "gemini-cli",
  harness_version: "0.36.0",
  profile_version: "old",
  cache_age_seconds: 10,
  last_seen_at: new Date().toISOString(),
  revoked_at: null,
  stale: false,
  update_available: true,
  cli_status: "outdated",
  config: "behind",
};
const fresh: MyDevice = {
  ...laptop,
  id: "d2",
  name: null,
  os: null,
  harness: null,
  harness_version: null,
  cli_version: null,
  last_seen_at: null,
  stale: true,
  update_available: false,
  cli_status: "unknown",
  config: "unknown",
};

const noop = () => undefined;

function list(...devices: MyDevice[]): MyDeviceList {
  return {
    latest_cli_version: "0.5.0",
    min_cli_version: null,
    stale_after_seconds: 259200,
    live_version: "abc",
    devices,
  };
}

describe("MyDevicesTable (TEMPA-277)", () => {
  it("shows each device with its harness, CLI, config, last seen and a revoke button", () => {
    const html = renderToStaticMarkup(<MyDevicesTable devices={[laptop, fresh]} busy="d2" onRevoke={noop} />);
    expect(html).toContain("laptop");
    expect(html).toContain("darwin");
    expect(html).toContain("Gemini CLI"); // the harness by name, not its id
    expect(html).toContain("Update available");
    expect(html).toContain("Behind");
    expect(html).toContain("Not reported yet");
    expect(html).toContain("never");
    expect(html).toContain('aria-label="Revoke laptop"');
    expect(html).toContain('aria-label="Revoke unnamed device"');
    expect(html.match(/disabled=""/g)).toHaveLength(1); // the one being revoked
  });

  it("shows active logins beneath a device and keeps Revoke on an inactive one", () => {
    const login = {
      id: "d1",
      created_at: laptop.last_seen_at!,
      last_seen_at: laptop.last_seen_at,
      revoked_at: null,
      active: true,
      cli_version: null,
      harness: null,
      harness_version: null,
    };
    const devices = [{ ...laptop, logins: [login, { ...login, id: "d0", active: false }] }, fresh];
    const html = renderToStaticMarkup(<MyDevicesTable devices={devices} busy={null} onRevoke={noop} />);
    const [active, inactive] = html.split("<details");
    expect(active!.split('aria-label="Active logins on laptop"')[1]!.match(/<li>/g)).toHaveLength(1);
    expect(inactive).toContain("Inactive (1)");
    expect(inactive).toContain('aria-label="Revoke unnamed device"');
  });

  it("sends someone without devices to Get started", () => {
    const html = renderToStaticMarkup(<MyDevicesTable devices={[]} busy={null} onRevoke={noop} />);
    expect(html).toContain("No devices yet");
    expect(html).toContain('href="/get-started"');
  });

  it("is open to everyone signed in, also without an admin role", () => {
    expect(allowedPath("/me/devices", [])).toBe(true);
  });
});

describe("SetupStatusCard (TEMPA-277)", () => {
  it("shows enrolled, in sync and CLI with the next step and its command", () => {
    const html = renderToStaticMarkup(<SetupStatusCard status={setupStatus(list(laptop))} />);
    expect(html).toContain("Enrolled");
    expect(html).toContain("1 device logged in");
    expect(html).toContain("Config in sync");
    expect(html).toContain("1 device behind");
    expect(html).toContain("CLI up to date");
    expect(html).toContain("Next: Get the current config");
    expect(html).toContain("<code>tempa sync</code>");
    expect(html).toContain('href="/me/devices"');
  });

  it("starts someone without a device at Get started", () => {
    const html = renderToStaticMarkup(<SetupStatusCard status={setupStatus(list())} />);
    expect(html).toContain("No device logged in yet");
    expect(html).toContain("Next: Install Tempa and log in");
    expect(html).toContain('href="/get-started"');
  });
});
