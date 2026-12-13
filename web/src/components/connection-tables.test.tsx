import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { McpClientInfo, McpConnection } from "@/lib/api-types";
import { allowedPath } from "@/lib/nav";
import { ConnectionsTable, McpClientsTable, providerLabel } from "./connection-tables";

const claude: McpConnection = {
  id: "g1",
  client_id: "tmc_abc",
  client_name: "Claude",
  redirect_host: "claude.ai",
  scopes: ["mcp", "offline_access"],
  provider: "google",
  connected_at: "2026-11-01T09:00:00Z",
  last_used_at: null,
  ends_at: "2026-12-01T09:00:00Z",
  status: "active",
};
const cli: McpConnection = {
  ...claude,
  id: "g2",
  client_name: "Claude Code",
  redirect_host: "localhost:33418",
  scopes: ["mcp"],
  provider: "entra",
  last_used_at: "2026-11-01T10:00:00Z",
};

const noop = () => undefined;

describe("ConnectionsTable", () => {
  it("shows each app with where it returns, the login and a disconnect button", () => {
    const html = renderToStaticMarkup(
      <ConnectionsTable connections={[claude, cli]} busy="g2" onDisconnect={noop} />,
    );
    expect(html).toContain("Claude Code");
    expect(html).toContain("localhost:33418");
    expect(html).toContain("Google");
    expect(html).toContain("Microsoft");
    expect(html).toContain("never");
    expect(html).toContain('aria-label="Disconnect Claude"');
    expect(html).toContain("one hour"); // no offline_access
    expect(html.match(/disabled=""/g)).toHaveLength(1); // the one being disconnected
  });

  it("explains how to connect when there is nothing", () => {
    const html = renderToStaticMarkup(<ConnectionsTable connections={[]} busy={null} onDisconnect={noop} />);
    expect(html).toContain("No connected apps");
  });

  it("names unknown logins as they come", () => {
    expect(providerLabel("email")).toBe("E-mail link");
    expect(providerLabel("other")).toBe("other");
  });
});

describe("McpClientsTable", () => {
  it("lists registered clients with their redirect URIs and connection counts, no people", () => {
    const client: McpClientInfo = {
      client_id: "tmc_abc",
      client_name: "Claude",
      redirect_uris: ["https://claude.ai/api/mcp/auth_callback"],
      software_id: "claude-ai",
      software_version: "1.0",
      created_at: "2026-11-01T09:00:00Z",
      last_used_at: null,
      active_connections: 3,
    };
    const html = renderToStaticMarkup(<McpClientsTable clients={[client]} />);
    expect(html).toContain("https://claude.ai/api/mcp/auth_callback");
    expect(html).toContain("claude-ai 1.0");
    expect(html).toContain(">3<");
  });
});

describe("ConnectionsTable for the whole organisation", () => {
  const bobs: McpConnection = { ...claude, id: "g3", person: { email: "bob@example.com", name: "Bob" } };
  const removed: McpConnection = { ...cli, id: "g4", person: null };

  it("names the person each app acts as", () => {
    const html = renderToStaticMarkup(
      <ConnectionsTable connections={[bobs, removed]} busy={null} onDisconnect={noop} showPerson />,
    );
    expect(html).toContain(">Person<");
    expect(html).toContain("Bob (bob@example.com)");
    expect(html).toContain("a removed member");
    expect(html).toContain('aria-label="Disconnect Claude of Bob (bob@example.com)"');
  });

  it("has no person column in the viewer's own list", () => {
    const html = renderToStaticMarkup(
      <ConnectionsTable connections={[bobs]} busy={null} onDisconnect={noop} />,
    );
    expect(html).not.toContain(">Person<");
    expect(html).not.toContain("bob@example.com");
  });

  it("says nobody has connected an app yet", () => {
    const html = renderToStaticMarkup(
      <ConnectionsTable connections={[]} busy={null} onDisconnect={noop} showPerson />,
    );
    expect(html).toContain("Nobody in this organisation has connected an app");
  });
});

describe("the Connected apps pages", () => {
  it("are open to everyone signed in: your own under Me, and Settings sends a non-owner there", () => {
    expect(allowedPath("/me/connections", [])).toBe(true);
    expect(allowedPath("/settings/connections", [])).toBe(true);
    expect(allowedPath("/operator/mcp-clients", [], false)).toBe(false);
    expect(allowedPath("/operator/mcp-clients", [], true)).toBe(true);
  });
});
