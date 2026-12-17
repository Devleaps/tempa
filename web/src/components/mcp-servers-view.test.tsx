import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { McpSignIn, MyDevice, MyDeviceList } from "@/lib/api-types";
import { actionsFor, missingSignIns, safeAuthorizeUrl, serverName } from "@/lib/mcp-servers";
import { setupStatus } from "@/lib/my-devices";
import { MY_SERVERS_HREF, allowedPath } from "@/lib/nav";
import { McpServersTable } from "./mcp-servers-view";

const atlas: McpSignIn = {
  endpoint: "company-docs",
  description: "Atlas, the second brain",
  origin: "https://docs.example.org",
  status: "not_connected",
  connected_at: null,
  last_used_at: null,
  failed_at: null,
  scope: null,
  in_profile: true,
  connect_url: "https://tempa.test/me/servers?connect=company-docs",
};
const connected: McpSignIn = {
  ...atlas,
  status: "connected",
  connected_at: "2026-11-07T10:00:00Z",
  last_used_at: "2026-11-07T11:00:00Z",
  scope: "read",
};
const noop = () => undefined;

function table(items: McpSignIn[], highlight: string | null = null): string {
  return renderToStaticMarkup(
    <McpServersTable items={items} highlight={highlight} busy={false} onConnect={noop} onDisconnect={noop} />,
  );
}

describe("Me, MCP servers (TEMPA-283)", () => {
  it("lists each server with Connect while it is not connected", () => {
    const html = table([atlas], "company-docs");
    expect(html).toContain("Atlas, the second brain");
    expect(html).toContain("https://docs.example.org");
    expect(html).toContain("Not connected");
    expect(html).toContain('aria-label="Connect Atlas, the second brain (company-docs)"');
    expect(html).not.toContain(">Disconnect<");
    expect(html).toContain("bg-accent/5"); // the server the link pointed at
  });

  it("offers Reconnect and Disconnect once connected, and Reconnect when the server refused the sign-in", () => {
    const html = table([connected]);
    expect(html).toContain("Connected");
    expect(html).toContain(">Reconnect<");
    expect(html).toContain(">Disconnect<");
    expect(actionsFor({ ...atlas, status: "needs_reconnect" })).toEqual({
      connect: "Reconnect",
      disconnect: true,
    });
  });

  it("only disconnects a sign-in that is no longer in the profile", () => {
    expect(actionsFor({ ...connected, in_profile: false })).toEqual({ connect: null, disconnect: true });
    expect(table([{ ...connected, in_profile: false }])).toContain("no longer in your profile");
  });

  it("says so when there is nothing to sign in to", () => {
    expect(table([])).toContain("Nothing to sign in to");
  });

  it("sends the browser only to an https sign-in", () => {
    expect(safeAuthorizeUrl("https://docs.example.org/oauth/authorize?x=1")).toBe(
      "https://docs.example.org/oauth/authorize?x=1",
    );
    expect(safeAuthorizeUrl("http://localhost:3000/oauth")).toBe("http://localhost:3000/oauth");
    for (const bad of ["javascript:alert(1)", "http://docs.example.org/oauth", "//evil.example", 42, null]) {
      expect(safeAuthorizeUrl(bad)).toBeNull();
    }
  });

  it("is open to everyone signed in", () => {
    expect(allowedPath(MY_SERVERS_HREF, [])).toBe(true);
    expect(serverName({ endpoint: "linear", description: null })).toBe("linear");
  });
});

describe("the overview's next step", () => {
  const device: MyDevice = {
    id: "d1",
    name: "laptop",
    user: "dev@example.com",
    node: "team-data",
    os: "darwin",
    cli_version: "0.5.0",
    harness: "claude-code",
    harness_version: "2.1.300",
    profile_version: "abc",
    cache_age_seconds: 10,
    last_seen_at: new Date().toISOString(),
    revoked_at: null,
    stale: false,
    update_available: false,
    cli_status: "current",
    config: "in_sync",
  };
  const list: MyDeviceList = {
    latest_cli_version: "0.5.0",
    min_cli_version: null,
    stale_after_seconds: 259200,
    live_version: "abc",
    devices: [device],
  };

  it("asks to connect the company context while a server of the profile is missing", () => {
    const next = setupStatus(list, [atlas]).next;
    expect(next.title).toBe("Connect your company context");
    expect(next.body).toContain("Atlas, the second brain (company-docs)");
    expect(next.href).toBe(MY_SERVERS_HREF);
    expect(missingSignIns([connected, { ...atlas, in_profile: false }])).toEqual([]);
  });

  it("drops the step once everything is connected", () => {
    expect(setupStatus(list, [connected]).next.title).toBe("You are set up");
    expect(setupStatus(list).next.title).toBe("You are set up");
  });

  it("still asks to install first", () => {
    expect(setupStatus({ ...list, devices: [] }, [atlas]).next.title).toBe("Install Tempa and log in");
  });
});
