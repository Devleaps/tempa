import { describe, expect, it } from "vitest";
import type { MyDevice, MyDeviceList } from "./api-types";
import { setupStatus, updateCommand } from "./my-devices";

const today = new Date().toISOString();

function device(fields: Partial<MyDevice> = {}): MyDevice {
  return {
    id: "d1",
    name: "laptop",
    user: "dev@example.com",
    node: "team-data",
    os: "darwin",
    cli_version: "0.5.0",
    harness: "claude-code",
    harness_version: "2.1.302",
    profile_version: "abc123",
    cache_age_seconds: 10,
    last_seen_at: today,
    revoked_at: null,
    stale: false,
    update_available: false,
    cli_status: "current",
    config: "in_sync",
    ...fields,
  };
}

function list(...devices: MyDevice[]): MyDeviceList {
  return {
    latest_cli_version: "0.5.0",
    min_cli_version: null,
    stale_after_seconds: 259200,
    live_version: "abc123",
    devices,
  };
}

const states = (l: MyDeviceList) => setupStatus(l).checks.map((c) => c.state);

describe("the developer's setup status (TEMPA-277)", () => {
  it("sends someone without a device to Get started", () => {
    const status = setupStatus(list());
    expect(states(list())).toEqual(["todo", "todo", "todo"]);
    expect(status.next.title).toBe("Install Tempa and log in");
    expect(status.next.href).toBe("/get-started");
  });

  it("says a device that never reported should start a session", () => {
    const fresh = device({ last_seen_at: null, cli_version: null, cli_status: "unknown", config: "unknown" });
    const status = setupStatus(list(fresh));
    expect(states(list(fresh))).toEqual(["ok", "unknown", "unknown"]);
    expect(status.next.title).toBe("Start a session");
  });

  it("puts a required update before a config that is behind", () => {
    const old = device({ name: "old", cli_status: "unsupported", update_available: true });
    const behind = device({ id: "d2", name: "vm", config: "behind" });
    const status = setupStatus(list(old, behind));
    expect(states(list(old, behind))).toEqual(["ok", "warn", "warn"]);
    expect(status.checks[0].detail).toBe("2 devices logged in");
    expect(status.next.title).toContain("requires a newer version");
    expect(status.next.body).toContain("old");
    expect(status.next.command).toBe(updateCommand("claude-code"));
  });

  it("asks for a sync when a device runs an older config", () => {
    const status = setupStatus(list(device({ config: "behind" })));
    expect(status.next.title).toBe("Get the current config");
    expect(status.next.command).toBe("tempa sync");
    expect(status.next.href).toBe("/me/devices");
  });

  it("offers an available update once the config is in sync", () => {
    const status = setupStatus(
      list(device({ cli_status: "outdated", update_available: true, harness: "codex" })),
    );
    expect(states(list(device({ cli_status: "outdated" })))).toEqual(["ok", "ok", "warn"]);
    expect(status.next.title).toBe("Update Tempa");
    expect(status.next.command).toContain("codex plugin");
  });

  it("says when there is nothing to do", () => {
    const status = setupStatus(list(device()));
    expect(states(list(device()))).toEqual(["ok", "ok", "ok"]);
    expect(status.next.title).toBe("You are set up");
    expect(status.next.command).toBeUndefined();
  });

  it("has no update command for a harness without one, so the step links the docs", () => {
    expect(updateCommand("antigravity")).toBeNull();
    expect(updateCommand(null)).toBeNull();
    const status = setupStatus(list(device({ cli_status: "outdated", harness: "antigravity" })));
    expect(status.next.command).toBeUndefined();
    expect(status.next.href).toBe("/docs/install");
  });
});
