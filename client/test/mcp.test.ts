import { readFileSync, readdirSync, statSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { ListRootsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { afterEach, describe, expect, it } from "vitest";
import { z } from "zod";

import { proxyOptions, watchRoots } from "../src/commands/mcp.js";
import { run } from "../src/cli.js";
import { antigravityMcpCheck } from "../src/doctor.js";
import type { Harness, McpEndpoint } from "../src/generated/index.js";
import { McpProxy, exposedUri, splitName, splitUri } from "../src/mcp/proxy.js";
import { proxyWorkspace, recordHookWorkspace, rootDir, startWorkspace } from "../src/mcp/workspace.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const why = { node: "devleaps", mode: "extendable" as const, version: "v" };

/** A streamable-HTTP MCP server that only accepts `Authorization: Bearer <valid token>`. */
async function fakeUpstream(name: string) {
  const state = { validToken: `${name}-key-1`, requests: [] as string[] };
  const build = () => {
    const server = new McpServer({ name, version: "1.0.0" });
    server.registerTool(
      "search",
      { description: "Search", inputSchema: { q: z.string() } },
      async ({ q }) => ({
        content: [{ type: "text", text: `${name} results for ${q}` }],
      }),
    );
    server.registerTool("delete", { description: "Delete everything" }, async () => ({
      content: [{ type: "text", text: "deleted" }],
    }));
    server.registerResource(
      "handbook",
      "atlas://doc/handbook",
      { description: "The handbook" },
      async (uri) => ({
        contents: [{ uri: uri.href, text: "Be kind." }],
      }),
    );
    server.registerPrompt(
      "summarise",
      { description: "Summarise", argsSchema: { topic: z.string() } },
      ({ topic }) => ({
        messages: [{ role: "user", content: { type: "text", text: `Summarise ${topic}` } }],
      }),
    );
    return server;
  };
  const http = createServer(async (req, res) => {
    const auth = req.headers.authorization ?? "";
    state.requests.push(auth);
    if (auth !== `Bearer ${state.validToken}`) {
      res.writeHead(401).end("unauthorized");
      return;
    }
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : undefined;
    const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined });
    const server = build();
    res.on("close", () => {
      void transport.close();
      void server.close();
    });
    await server.connect(transport);
    await transport.handleRequest(req, res, body);
  });
  await new Promise<void>((resolve) => http.listen(0, "127.0.0.1", resolve));
  const url = `http://127.0.0.1:${(http.address() as AddressInfo).port}/mcp`;
  return { url, state, close: () => http.close() };
}

const closers: (() => void)[] = [];
afterEach(() => {
  while (closers.length) closers.pop()?.();
});

async function setup(endpoints: McpEndpoint[], harness: Harness = "claude-code") {
  const ctx = testContext({ now: () => Date.now() });
  const cp = new FakeControlPlane({ now: Date.now() }, undefined, [TEST_SIGNING_KEY]);
  const upstreams = new Map<string, Awaited<ReturnType<typeof fakeUpstream>>>();
  for (const e of endpoints) {
    const up = await fakeUpstream(e.name);
    closers.push(up.close);
    upstreams.set(e.name, up);
  }
  const sessions: { endpoint: string; repo: string | null }[] = [];
  let issued = 1;
  cp.extra["POST /v1/mcp/session"] = (req) => {
    const body = JSON.parse(req.body) as { endpoint: string; repo: string | null };
    sessions.push(body);
    const up = upstreams.get(body.endpoint);
    const e = endpoints.find((x) => x.name === body.endpoint);
    if (!up || !e)
      return { status: 403, json: { detail: `MCP endpoint '${body.endpoint}' is not in your profile` } };
    return {
      json: {
        endpoint: e.name,
        url: up.url,
        headers: { Authorization: `Bearer ${e.name}-key-${issued}` },
        tools: e.tools ?? null,
        expires_in: 3600,
      },
    };
  };
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(Date.now(), { mcp: endpoints }) });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  ctx.cwd = repo;
  const options = await proxyOptions(ctx, harness);
  const proxy = new McpProxy(ctx, { ...options, log: () => undefined });
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
  await proxy.server.connect(serverSide);
  const client = new Client({ name: "claude-code-test", version: "1" });
  await client.connect(clientSide);
  closers.push(() => void client.close());
  closers.push(() => void proxy.close());
  return {
    ctx,
    client,
    sessions,
    upstreams,
    rotate: (name: string) => {
      issued += 1;
      const up = upstreams.get(name);
      if (up) up.state.validToken = `${name}-key-${issued}`;
    },
  };
}

const endpoint = (name: string, tools: string[] | null): McpEndpoint => ({
  name,
  url: "https://placeholder.example.test",
  auth: "tempa-device",
  tools,
  why,
});

describe("tempa mcp proxy", () => {
  it("exposes only allowlisted tools, prefixed with the endpoint, and forwards calls", async () => {
    const { client, sessions } = await setup([endpoint("company-docs", ["search"]), endpoint("tools", null)]);
    const { tools } = await client.listTools();
    expect(tools.map((t) => t.name).sort()).toEqual([
      "company-docs__search",
      "tools__delete",
      "tools__search",
      "work_item",
      "work_step",
    ]);
    const result = await client.callTool({ name: "company-docs__search", arguments: { q: "onboarding" } });
    expect(result.content).toEqual([{ type: "text", text: "company-docs results for onboarding" }]);
    await expect(client.callTool({ name: "company-docs__delete", arguments: {} })).rejects.toThrow(
      /not on your profile's allowlist/,
    );
    expect(sessions[0]).toEqual({
      endpoint: "company-docs",
      repo: "git@github.com:Devleaps/shop.git",
      harness: "claude-code",
    });
  });

  it("asks for the session as Copilot when Copilot started it (TEMPA-164)", async () => {
    const { client, sessions } = await setup([endpoint("company-docs", ["search"])], "copilot");
    await client.callTool({ name: "company-docs__search", arguments: { q: "x" } });
    expect(sessions[0]).toEqual({
      endpoint: "company-docs",
      repo: "git@github.com:Devleaps/shop.git",
      harness: "copilot",
    });
  });

  it("asks for the session as the Gemini CLI when its extension started it (TEMPA-155)", async () => {
    const { client, sessions } = await setup([endpoint("company-docs", ["search"])], "gemini-cli");
    await client.callTool({ name: "company-docs__search", arguments: { q: "x" } });
    expect(sessions[0]).toMatchObject({ endpoint: "company-docs", harness: "gemini-cli" });
  });

  it("reads CLAUDE_PROJECT_DIR only for Claude Code", async () => {
    const ctx = testContext();
    ctx.cwd = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    ctx.env.CLAUDE_PROJECT_DIR = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/other.git" });
    ctx.fetch = () => Promise.reject(new TypeError("offline"));
    expect((await proxyOptions(ctx, "copilot")).repo).toBe("git@github.com:Devleaps/shop.git");
    // Gemini starts the server in ${workspacePath}, the extension's `cwd`, and sets CLAUDE_PROJECT_DIR only for hooks.
    expect((await proxyOptions(ctx, "gemini-cli")).repo).toBe("git@github.com:Devleaps/shop.git");
    expect((await proxyOptions(ctx)).repo).toBe("git@github.com:Devleaps/other.git");
  });

  it("takes Copilot's project from TEMPA_PROJECT_DIR, since the CLI starts plugin servers in the plugin (TEMPA-167)", async () => {
    const ctx = testContext();
    // The Copilot CLI starts a plugin's MCP server in the plugin's folder with a bare environment; the plugin's
    // .mcp.json passes the session's directory as TEMPA_PROJECT_DIR from ${PWD}.
    ctx.cwd = tempDir();
    ctx.env.TEMPA_PROJECT_DIR = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    ctx.fetch = () => Promise.reject(new TypeError("offline"));
    expect((await proxyOptions(ctx, "copilot")).repo).toBe("git@github.com:Devleaps/shop.git");
    expect((await proxyOptions(ctx, "gemini-cli")).repo).not.toBe("git@github.com:Devleaps/shop.git");
    // A harness that leaves the variable unexpanded (VS Code, an older CLI) falls back to the working directory.
    ctx.cwd = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/other.git" });
    ctx.env.TEMPA_PROJECT_DIR = "${PWD}";
    expect((await proxyOptions(ctx, "copilot")).repo).toBe("git@github.com:Devleaps/other.git");
  });

  it("refuses a harness it does not know", async () => {
    const ctx = testContext();
    expect(await run(["mcp", "--harness", "emacs"], ctx)).toBe(2);
    expect(ctx.err.join("\n")).toContain("Unknown harness: emacs");
  });

  it("forwards resources and prompts with the endpoint prefix", async () => {
    const { client } = await setup([endpoint("company-docs", null)]);
    const { resources } = await client.listResources();
    expect(resources).toEqual([
      expect.objectContaining({
        name: "company-docs__handbook",
        uri: exposedUri("company-docs", "atlas://doc/handbook"),
      }),
    ]);
    const read = await client.readResource({ uri: resources[0]?.uri as string });
    expect(read.contents[0]).toMatchObject({ text: "Be kind." });
    const { prompts } = await client.listPrompts();
    expect(prompts.map((p) => p.name)).toEqual(["company-docs__summarise"]);
    const prompt = await client.getPrompt({ name: "company-docs__summarise", arguments: { topic: "TDD" } });
    expect(prompt.messages[0]?.content).toEqual({ type: "text", text: "Summarise TDD" });
  });

  it("gets a new session when the upstream answers 401", async () => {
    const { client, sessions, rotate } = await setup([endpoint("company-docs", null)]);
    await client.listTools();
    expect(sessions).toHaveLength(1);
    rotate("company-docs");
    const result = await client.callTool({ name: "company-docs__search", arguments: { q: "x" } });
    expect(result.isError).toBeFalsy();
    expect(sessions).toHaveLength(2);
  });

  it("keeps working when one endpoint is refused, and never writes upstream keys to disk", async () => {
    const { ctx, client } = await setup([endpoint("company-docs", null)]);
    const proxy = new McpProxy(ctx, {
      profile: makeProfile(Date.now(), { mcp: [endpoint("company-docs", null), endpoint("payroll", null)] }),
      repo: null,
      log: () => undefined,
    });
    const [a, b] = InMemoryTransport.createLinkedPair();
    await proxy.server.connect(b);
    const c = new Client({ name: "t", version: "1" });
    await c.connect(a);
    expect((await c.listTools()).tools.map((t) => t.name)).toContain("company-docs__search");
    await c.close();
    await proxy.close();
    await client.listTools();
    const files: string[] = [];
    const walk = (dir: string) => {
      for (const name of readdirSync(dir)) {
        const p = join(dir, name);
        if (statSync(p).isDirectory()) walk(p);
        else files.push(p);
      }
    };
    walk(ctx.tempaHome);
    for (const f of files) expect(readFileSync(f, "utf8")).not.toContain("-key-");
  });

  it("explains itself when there is no profile", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    const options = await proxyOptions(ctx);
    const proxy = new McpProxy(ctx, { ...options, log: () => undefined });
    const [a, b] = InMemoryTransport.createLinkedPair();
    await proxy.server.connect(b);
    const c = new Client({ name: "t", version: "1" });
    await c.connect(a);
    expect(c.getInstructions()).toContain("Tempa shared context is not available");
    expect((await c.listTools()).tools).toEqual([]);
    await c.close();
    await proxy.close();
  });

  it("splits exposed names and URIs", () => {
    expect(splitName("company-docs__list_documents")).toEqual({
      endpoint: "company-docs",
      name: "list_documents",
    });
    expect(splitName("nope")).toBeUndefined();
    expect(splitUri(exposedUri("a", "atlas://doc/1?x=y"))).toEqual({
      endpoint: "a",
      uri: "atlas://doc/1?x=y",
    });
  });
});

describe("tempa mcp --harness antigravity finds its repo (TEMPA-181)", () => {
  const SHOP = "git@github.com:Devleaps/shop.git";
  const ATLAS = "git@github.com:Devleaps/atlas.git";

  /** The proxy as `tempa mcp --harness antigravity` starts it, with a client that may send roots. */
  async function start(options: { cwd: string; hookSaw?: string; roots?: string[] }) {
    const ctx = testContext({ now: () => Date.now() });
    const cp = new FakeControlPlane({ now: Date.now() }, undefined, [TEST_SIGNING_KEY]);
    const up = await fakeUpstream("company-docs");
    closers.push(up.close);
    const sessions: { repo: string | null; harness?: string }[] = [];
    cp.extra["POST /v1/mcp/session"] = (req) => {
      sessions.push(JSON.parse(req.body) as { repo: string | null });
      return {
        json: {
          endpoint: "company-docs",
          url: up.url,
          headers: { Authorization: "Bearer company-docs-key-1" },
          tools: ["search"],
          expires_in: 3600,
        },
      };
    };
    cp.extra["GET /v1/profile"] = (req) => ({
      json: cp.profileFor(req, { mcp: [endpoint("company-docs", ["search"])] }),
    });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    ctx.cwd = options.cwd;
    if (options.hookSaw) recordHookWorkspace(ctx, options.hookSaw);
    const first = startWorkspace(ctx);
    const proxy = new McpProxy(ctx, {
      ...(await proxyOptions(ctx, "antigravity", first.dir)),
      log: () => undefined,
    });
    watchRoots(ctx, proxy, "antigravity", first);
    const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
    await proxy.server.connect(serverSide);
    const roots = options.roots;
    const client = new Client(
      { name: "antigravity-test", version: "1" },
      roots ? { capabilities: { roots: {} } } : {},
    );
    if (roots)
      client.setRequestHandler(ListRootsRequestSchema, () => ({
        roots: roots.map((dir) => ({ uri: pathToFileURL(dir).href, name: "workspace" })),
      }));
    await client.connect(clientSide);
    closers.push(() => void client.close());
    closers.push(() => void proxy.close());
    return { ctx, client, sessions };
  }

  it("serves the repo the client's MCP roots name, as Antigravity", async () => {
    const bridge = gitRepo(tempDir(), { origin: SHOP });
    const atlas = gitRepo(tempDir(), { origin: ATLAS });
    const { ctx, client, sessions } = await start({ cwd: bridge, roots: [atlas] });
    await client.callTool({ name: "company-docs__search", arguments: { q: "x" } });
    expect(sessions.at(-1)).toEqual({ endpoint: "company-docs", repo: ATLAS, harness: "antigravity" });
    expect(proxyWorkspace(ctx)).toMatchObject({ dir: atlas, source: "roots" });
    expect(antigravityMcpCheck(ctx)).toMatchObject({ status: "pass" });
  });

  it("without roots, serves the workspace the hook saw last", async () => {
    const atlas = gitRepo(tempDir(), { origin: ATLAS });
    const { ctx, client, sessions } = await start({ cwd: tempDir(), hookSaw: atlas });
    await client.callTool({ name: "company-docs__search", arguments: { q: "x" } });
    expect(sessions.at(-1)).toMatchObject({ repo: ATLAS, harness: "antigravity" });
    expect(proxyWorkspace(ctx)).toMatchObject({ dir: atlas, source: "hook" });
  });

  it("falls back to its working directory, and tempa doctor says so", async () => {
    const bridge = gitRepo(tempDir(), { origin: SHOP });
    const gone = join(tempDir(), "deleted-checkout");
    const { ctx, client, sessions } = await start({ cwd: bridge, hookSaw: gone });
    await client.callTool({ name: "company-docs__search", arguments: { q: "x" } });
    expect(sessions.at(-1)).toMatchObject({ repo: SHOP });
    expect(antigravityMcpCheck(ctx)).toMatchObject({
      status: "warn",
      detail: expect.stringContaining(bridge),
    });
  });

  it("reads roots that are not local files as no roots", () => {
    expect(rootDir([{ uri: "https://example.com/repo" }])).toBeUndefined();
    const spaced = join(tempDir(), "a b");
    expect(rootDir([{ uri: pathToFileURL(spaced).href }])).toBe(spaced);
    expect(rootDir(undefined)).toBeUndefined();
  });

  it("is not started yet as far as tempa doctor knows", () => {
    expect(antigravityMcpCheck(testContext())).toMatchObject({ status: "pass" });
  });
});
