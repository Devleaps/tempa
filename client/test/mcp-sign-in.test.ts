// MCP servers each person signs in to themselves (TEMPA-283), as the CLI sees them: the proxy's 428 becomes a
// tool error with the link, the person's own token is used once they connected, a refused token is renewed
// with `refresh: true`, and `tempa status` lists what is not connected.
import { readFileSync, readdirSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { afterEach, describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { proxyOptions } from "../src/commands/mcp.js";
import type { McpEndpoint } from "../src/generated/index.js";
import { McpProxy } from "../src/mcp/proxy.js";
import { hasPerUser, signInNotice, unconnected } from "../src/mcp/sign-ins.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const why = { node: "devleaps", mode: "extendable" as const, version: "v" };
const CONNECT_URL = "https://tempa.example.test/me/servers?connect=company-docs";
const COLLECTIONS: Record<string, string[]> = {
  "at-dev": ["Engineering", "Handbook"],
  "at-sales": ["Customers", "Engineering", "Handbook", "Proposals"],
};

const closers: (() => void)[] = [];
afterEach(() => {
  while (closers.length) closers.pop()?.();
});

/** Atlas: answers list_collections with what the bearer token's person may read; 401 for any other token. */
async function fakeAtlas() {
  const state = { valid: new Set<string>(), seen: [] as string[] };
  const http = createServer(async (req, res) => {
    const token = (req.headers.authorization ?? "").replace(/^Bearer /, "");
    state.seen.push(token);
    const person = token.replace(/-\d+$/, "");
    if (!state.valid.has(token) || !COLLECTIONS[person]) {
      res.writeHead(401).end("unauthorized");
      return;
    }
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : undefined;
    const server = new McpServer({ name: "atlas", version: "1.0.0" });
    server.registerTool("list_collections", { description: "Collections" }, async () => ({
      content: [{ type: "text", text: (COLLECTIONS[person] ?? []).join(", ") }],
    }));
    const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined });
    res.on("close", () => {
      void transport.close();
      void server.close();
    });
    await server.connect(transport);
    await transport.handleRequest(req, res, body);
  });
  await new Promise<void>((resolve) => http.listen(0, "127.0.0.1", resolve));
  closers.push(() => http.close());
  return { url: `http://127.0.0.1:${(http.address() as AddressInfo).port}/mcp`, state };
}

const SECOND_BRAIN: McpEndpoint = {
  name: "company-docs",
  description: "Atlas, the second brain",
  url: "https://atlas.example.test/mcp",
  auth: "per-user",
  tools: ["list_collections"],
  why,
};

async function setup(person: "at-dev" | "at-sales") {
  const atlas = await fakeAtlas();
  const ctx = testContext({ now: () => Date.now() });
  const cp = new FakeControlPlane({ now: Date.now() }, undefined, [TEST_SIGNING_KEY]);
  const control = { connected: false, issued: 0, requests: [] as Record<string, unknown>[] };
  cp.extra["POST /v1/mcp/session"] = (req) => {
    const body = JSON.parse(req.body) as Record<string, unknown>;
    control.requests.push(body);
    if (!control.connected) {
      return {
        status: 428,
        json: {
          detail: `Atlas is not connected for you yet. Open ${CONNECT_URL} to connect (one click), then try again.`,
          endpoint: "company-docs",
          connect_url: CONNECT_URL,
        },
      };
    }
    control.issued += 1;
    const token = `${person}-${control.issued}`;
    atlas.state.valid.add(token);
    return {
      json: {
        endpoint: "company-docs",
        url: atlas.url,
        headers: { Authorization: `Bearer ${token}` },
        tools: ["list_collections"],
        expires_in: 3600,
      },
    };
  };
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(Date.now(), { mcp: [SECOND_BRAIN] }) });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  ctx.cwd = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  const proxy = new McpProxy(ctx, { ...(await proxyOptions(ctx)), log: () => undefined });
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
  await proxy.server.connect(serverSide);
  const client = new Client({ name: "claude-code-test", version: "1" });
  await client.connect(clientSide);
  closers.push(() => void client.close());
  closers.push(() => void proxy.close());
  return { ctx, cp, client, control, atlas };
}

function text(result: Awaited<ReturnType<Client["callTool"]>>): string {
  return (result.content as { type: string; text: string }[]).map((c) => c.text).join("");
}

describe("per-user MCP endpoints in the proxy", () => {
  it("shows the link as a tool error until the person connected", async () => {
    const { client } = await setup("at-dev");
    const { tools } = await client.listTools();
    const placeholder = tools.find((t) => t.name === "company-docs__list_collections");
    expect(placeholder?.description).toContain(CONNECT_URL);
    const result = await client.callTool({ name: "company-docs__list_collections", arguments: {} });
    expect(result.isError).toBe(true);
    expect(text(result)).toContain("not connected for you yet");
    expect(text(result)).toContain(CONNECT_URL);
  });

  it("uses the person's own token once they connected", async () => {
    const dev = await setup("at-dev");
    await dev.client.callTool({ name: "company-docs__list_collections", arguments: {} });
    dev.control.connected = true;
    const mine = await dev.client.callTool({ name: "company-docs__list_collections", arguments: {} });
    expect(text(mine)).toBe("Engineering, Handbook");
    const sales = await setup("at-sales");
    sales.control.connected = true;
    const theirs = await sales.client.callTool({ name: "company-docs__list_collections", arguments: {} });
    expect(text(theirs)).toBe("Customers, Engineering, Handbook, Proposals");
  });

  it("asks for a renewed token after the server refused one, and keeps it in memory only", async () => {
    const { client, control, atlas, ctx } = await setup("at-dev");
    control.connected = true;
    await client.callTool({ name: "company-docs__list_collections", arguments: {} });
    atlas.state.valid.clear(); // revoked at Atlas: the next request gets 401
    const again = await client.callTool({ name: "company-docs__list_collections", arguments: {} });
    expect(text(again)).toBe("Engineering, Handbook");
    expect(control.requests.at(-1)).toMatchObject({ endpoint: "company-docs", refresh: true });
    expect(control.requests[0]).not.toHaveProperty("refresh");
    for (const file of readdirSync(ctx.home, { recursive: true, withFileTypes: true }))
      if (file.isFile())
        expect(readFileSync(join(file.parentPath, file.name), "utf8")).not.toContain("at-dev-");
  });
});

describe("unconnected sign-ins", () => {
  it("lists the profile's endpoints that still need a sign-in, with the link", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    cp.extra["GET /v1/me/connections"] = () => ({
      json: {
        connections: [
          {
            endpoint: "company-docs",
            description: "Atlas",
            status: "not_connected",
            in_profile: true,
            connect_url: CONNECT_URL,
          },
          { endpoint: "linear", description: null, status: "connected", in_profile: true, connect_url: "x" },
          {
            endpoint: "old",
            description: null,
            status: "needs_reconnect",
            in_profile: false,
            connect_url: null,
          },
        ],
      },
    });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    const items = await unconnected(ctx, undefined, 1000);
    expect(items.map((i) => i.endpoint)).toEqual(["company-docs"]);
    expect(signInNotice(items[0]!)).toBe(
      `Atlas (company-docs) is not connected for you yet. Open ${CONNECT_URL} to connect (one click).`,
    );
    expect(await run(["status"], ctx)).toBe(0);
    expect(ctx.out.join("\n")).toContain("MCP servers to connect:");
    expect(ctx.out.join("\n")).toContain(CONNECT_URL);
  });

  it("finds none on a control plane older than TEMPA-283", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    expect(await unconnected(ctx, undefined, 1000)).toEqual([]);
  });

  it("knows a profile with a per-user endpoint", () => {
    expect(hasPerUser(makeProfile(Date.now(), { mcp: [SECOND_BRAIN] }))).toBe(true);
    expect(hasPerUser(makeProfile(Date.now(), { mcp: [{ ...SECOND_BRAIN, auth: "tempa-device" }] }))).toBe(
      false,
    );
  });
});
