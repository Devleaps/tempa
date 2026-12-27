import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Device, DeviceLogin } from "@/lib/api-types";
import { byActivity, firstDevices, loginsToEnd } from "@/lib/devices";
import { FleetTable } from "./fleet-table";

const now = new Date().toISOString();
const login = (id: string, over: Partial<DeviceLogin> = {}): DeviceLogin => ({
  id,
  created_at: now,
  last_seen_at: now,
  revoked_at: null,
  active: true,
  cli_version: "0.4.0",
  harness: "claude-code",
  harness_version: "2.1.302",
  ...over,
});
const device = (name: string, over: Partial<Device> = {}): Device => ({
  id: `${name}-1`,
  name,
  user: "dev@example.com",
  node: "team-data",
  os: "darwin",
  cli_version: "0.4.0",
  harness: "claude-code",
  harness_version: "2.1.302",
  profile_version: "abc",
  cache_age_seconds: 1,
  last_seen_at: now,
  revoked_at: null,
  stale: false,
  update_available: false,
  config: "in_sync",
  logins: [login(`${name}-1`)],
  ...over,
});
const laptop = device("laptop", {
  logins: [login("laptop-1"), login("laptop-2"), login("laptop-3", { active: false })],
});
const old = device("old-desktop", { stale: true, logins: [login("old-1", { active: false })] });

const render = (devices: Device[], showInactive?: boolean) =>
  renderToStaticMarkup(<FleetTable devices={devices} showInactive={showInactive} />);

describe("FleetTable", () => {
  it("shows one row per device with only its active logins beneath it", () => {
    const html = render([laptop]);
    expect(html.match(/>laptop</g)).toHaveLength(1);
    const logins = html.split('aria-label="Active logins on laptop"')[1]!;
    expect(logins.match(/<li>/g)).toHaveLength(2);
    expect(html).not.toContain("Inactive");
  });

  it("moves a device without an active login to a collapsed Inactive group", () => {
    const html = render([laptop, old]);
    const [active, inactive] = html.split("<details");
    expect(active).toContain("laptop");
    expect(active).not.toContain("old-desktop");
    expect(inactive).toMatch(/^ class/); // no open attribute
    expect(inactive).toContain("Inactive (1)");
    expect(inactive).toContain("old-desktop");
    expect(inactive).not.toContain("Active logins on");
  });

  it("opens the group where the page filters on it", () => {
    expect(render([old], true)).toContain('<details open=""');
    expect(render([old])).toContain("No active devices");
  });

  it("still lists the devices of an API that does not send logins", () => {
    const html = render([{ ...laptop, logins: undefined }]);
    expect(html).toContain("laptop");
    expect(html).not.toContain("Active logins");
  });
});

describe("devices and logins", () => {
  it("splits on activity and names every login a revoke ends", () => {
    expect(byActivity([old, laptop])).toEqual({ active: [laptop], inactive: [old] });
    expect(firstDevices([old, laptop], 1)).toEqual([laptop]);
    expect(loginsToEnd(laptop)).toEqual(["laptop-1", "laptop-2", "laptop-3"]);
    expect(loginsToEnd(device("x", { logins: [login("gone", { revoked_at: now })] }))).toEqual([]);
    expect(loginsToEnd(device("x", { logins: undefined }))).toEqual([]);
  });
});
