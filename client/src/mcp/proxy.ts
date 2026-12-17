// The local MCP proxy: one stdio server, `tempa`, that forwards to the MCP endpoints of the current repo's
// profile. Claude Code sees upstream tools as `<endpoint>__<tool>` (so `mcp__tempa__<endpoint>__<tool>`),
// only those on the endpoint's allowlist; resources and prompts are prefixed the same way.
import type { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import type { Prompt, Resource, Tool } from "@modelcontextprotocol/sdk/types.js";
import {
  CallToolRequestSchema,
  ErrorCode,
  GetPromptRequestSchema,
  ListPromptsRequestSchema,
  ListResourcesRequestSchema,
  ListToolsRequestSchema,
  McpError,
  ReadResourceRequestSchema,
} from "@modelcontextprotocol/sdk/types.js";

import type { Context, FetchFn } from "../context.js";
import type { Harness, Profile } from "../generated/index.js";
import type { RepoContext } from "../sync.js";
import { VERSION } from "../version.js";
import { matchersOf, parseRef } from "../work/references.js";
import { knownStep, parseStep, stepLabel, stepNames } from "../work/steps.js";
import { reportStep, startWork } from "../work/track.js";
import { NotConnectedError } from "./sign-ins.js";
import { Upstream } from "./upstream.js";

/** Tempa's own tool (no `__`, so it never collides with `<endpoint>__<tool>`). */
export const WORK_ITEM_TOOL: Tool = {
  name: "work_item",
  description:
    "Tell Tempa which issue or user story you are working on, as soon as you start on one, so the team's " +
    "work board links to it. Pass the issue URL, a key like ABC-123, or #123 for this repo.",
  inputSchema: {
    type: "object",
    properties: {
      ref: { type: "string", description: "Issue or story: URL, key (ABC-123) or #123" },
      title: { type: "string", description: "The issue's title, when known" },
    },
    required: ["ref"],
  },
};

/** The steps a profile knows, as `develop.test` style names, for the work_step tool. */
export function workStepTool(profile: Profile | undefined): Tool {
  const names = stepNames(profile);
  return {
    name: "work_step",
    description:
      "Tell Tempa which step of the development process the current work is in, each time it moves on " +
      "(the skills say when), so the team's work board shows it." +
      (names.length ? ` Steps: ${names.join(", ")}.` : ""),
    inputSchema: {
      type: "object",
      properties: {
        step: { type: "string", description: "step or step.sub_step, for example develop.test" },
      },
      required: ["step"],
    },
  };
}

/**
 * What the agent sees of a per-user endpoint the person has not signed in to (TEMPA-283): its allowlisted
 * tools (or one `connect` tool), each answering with the message and the one-click link, so the agent can
 * tell the person instead of the endpoint silently missing.
 */
export function signInTools(upstream: Upstream | undefined, why: NotConnectedError): Tool[] {
  if (!upstream) return [];
  const names = upstream.endpoint.tools?.length ? upstream.endpoint.tools : ["connect"];
  return names.map((name) => ({
    name: exposedName(upstream.name, name),
    description: `Not available yet: ${why.message}`,
    inputSchema: { type: "object", additionalProperties: true },
  }));
}

export const SEP = "__";
const RESOURCE_SCHEME = "tempa:";
/** After a failed connection, try an endpoint again after this long. */
const RETRY_AFTER_MS = 30_000;

export function exposedName(endpoint: string, name: string): string {
  return `${endpoint}${SEP}${name}`;
}

export function splitName(exposed: string): { endpoint: string; name: string } | undefined {
  const i = exposed.indexOf(SEP);
  if (i <= 0) return undefined;
  return { endpoint: exposed.slice(0, i), name: exposed.slice(i + SEP.length) };
}

/** Resource URIs get the endpoint in front so two endpoints never collide: tempa://<endpoint>/<uri>. */
export function exposedUri(endpoint: string, uri: string): string {
  return `${RESOURCE_SCHEME}//${endpoint}/${encodeURIComponent(uri)}`;
}

export function splitUri(uri: string): { endpoint: string; uri: string } | undefined {
  const m = /^tempa:\/\/([^/]+)\/(.+)$/.exec(uri);
  return m ? { endpoint: m[1] as string, uri: decodeURIComponent(m[2] as string) } : undefined;
}

async function paginate<T>(fetchPage: (cursor?: string) => Promise<{ items: T[]; nextCursor?: string }>) {
  const all: T[] = [];
  let cursor: string | undefined;
  for (let i = 0; i < 50; i++) {
    const page = await fetchPage(cursor);
    all.push(...page.items);
    if (!page.nextCursor) break;
    cursor = page.nextCursor;
  }
  return all;
}

export interface ProxyOptions {
  profile?: Profile;
  /** Raw git remote of the repo (sent to /v1/mcp/session), null outside git. */
  repo: string | null;
  /** Why there is no profile, shown in the server instructions. */
  noProfileReason?: string;
  upstreamFetch?: FetchFn;
  log?: (line: string) => void;
  /** The repo the work_item tool records the work item for; without it the tool is not offered. */
  workRepo?: RepoContext;
  /** The harness that started the proxy (`tempa mcp --harness`); default Claude Code. */
  harness?: Harness;
}

export class McpProxy {
  readonly server: Server;
  private readonly upstreams = new Map<string, Upstream>();
  private readonly failedAt = new Map<string, number>();
  /** Per-user endpoints the person has not signed in to (TEMPA-283), with the message and link. */
  private readonly notConnected = new Map<string, NotConnectedError>();
  private readonly log: (line: string) => void;
  /** Requests wait for this: the workspace from the client's MCP roots (TEMPA-181). */
  private ready: Promise<void> = Promise.resolve();

  constructor(
    private readonly ctx: Context,
    private options: ProxyOptions,
  ) {
    this.log = options.log ?? ((line) => ctx.io.stderr(line));
    this.addUpstreams();
    this.server = new Server(
      { name: "tempa", version: VERSION },
      {
        capabilities: {
          tools: { listChanged: true },
          resources: { listChanged: true },
          prompts: { listChanged: true },
        },
        instructions: this.instructions(),
      },
    );
    this.register();
  }

  private addUpstreams(): void {
    const { profile, repo, upstreamFetch, harness } = this.options;
    for (const endpoint of profile?.mcp ?? [])
      this.upstreams.set(endpoint.name, new Upstream(this.ctx, endpoint, repo, upstreamFetch, harness));
  }

  /** Answer requests only once `until` settles, or after `ms` at the latest. */
  holdUntil(until: Promise<unknown>, ms: number): void {
    let timer: NodeJS.Timeout | undefined;
    const deadline = new Promise<void>((resolve) => {
      timer = setTimeout(resolve, ms);
      timer.unref();
    });
    const settled = until.then(
      () => undefined,
      () => undefined,
    );
    this.ready = Promise.race([settled, deadline]).finally(() => clearTimeout(timer));
  }

  /**
   * Serve another repo's profile (the workspace the client's roots name). The server instructions were sent at
   * initialize and stay; the client is told the lists changed.
   */
  async reload(options: ProxyOptions): Promise<void> {
    const old = [...this.upstreams.values()];
    this.options = { ...options, ...(this.options.log ? { log: this.options.log } : {}) };
    this.upstreams.clear();
    this.failedAt.clear();
    this.notConnected.clear();
    this.addUpstreams();
    await Promise.all(old.map((u) => u.close().catch(() => undefined)));
    await Promise.all([
      this.server.sendToolListChanged(),
      this.server.sendResourceListChanged(),
      this.server.sendPromptListChanged(),
    ]).catch(() => undefined);
  }

  private instructions(): string {
    const work = this.options.workRepo
      ? " When you start on an issue or user story, call work_item with its URL or key, and work_step each time the work moves to the next step."
      : "";
    const p = this.options.profile;
    if (!p) {
      const reason = (this.options.noProfileReason ?? "no profile for this repo").replace(/\.$/, "");
      return `Tempa shared context is not available: ${reason}. Run 'tempa sync' or 'tempa doctor'.${work}`;
    }
    const names = p.mcp.map((m) => `${m.name}${m.description ? ` (${m.description})` : ""}`);
    return names.length
      ? `Shared context from the Tempa profile for ${p.node.path}. Tools are named <endpoint>__<tool>. Endpoints: ${names.join("; ")}.${work}`
      : `The Tempa profile for ${p.node.path} has no MCP endpoints.${work}`;
  }

  /** Connected upstreams; one that fails is skipped (and retried later) so the others keep working. */
  private async connected(): Promise<{ upstream: Upstream; client: Client }[]> {
    const results = await Promise.all(
      [...this.upstreams.values()].map(async (upstream) => {
        const failed = this.failedAt.get(upstream.name);
        if (failed !== undefined && this.ctx.now() - failed < RETRY_AFTER_MS) return undefined;
        try {
          const client = await upstream.connect();
          this.failedAt.delete(upstream.name);
          this.notConnected.delete(upstream.name);
          return { upstream, client };
        } catch (err) {
          this.failedAt.set(upstream.name, this.ctx.now());
          if (err instanceof NotConnectedError) this.notConnected.set(upstream.name, err);
          this.log(`tempa mcp: cannot reach ${upstream.name}: ${(err as Error).message}`);
          return undefined;
        }
      }),
    );
    return results.filter((r): r is { upstream: Upstream; client: Client } => r !== undefined);
  }

  private async one(endpoint: string): Promise<{ upstream: Upstream; client: Client }> {
    const upstream = this.upstreams.get(endpoint);
    if (!upstream)
      throw new McpError(ErrorCode.InvalidParams, `Unknown endpoint '${endpoint}' in this profile`);
    try {
      const client = await upstream.connect();
      this.notConnected.delete(endpoint);
      return { upstream, client };
    } catch (err) {
      if (err instanceof NotConnectedError) this.notConnected.set(endpoint, err);
      throw new McpError(ErrorCode.InternalError, `Cannot reach ${endpoint}: ${(err as Error).message}`);
    }
  }

  private register(): void {
    this.server.setRequestHandler(ListToolsRequestSchema, async () => {
      await this.ready;
      const tools: Tool[] = this.options.workRepo ? [WORK_ITEM_TOOL, workStepTool(this.options.profile)] : [];
      for (const { upstream, client } of await this.connected()) {
        if (!client.getServerCapabilities()?.tools) continue;
        const list = await paginate(async (cursor) => {
          const r = await client.listTools(cursor ? { cursor } : {});
          return { items: r.tools, ...(r.nextCursor ? { nextCursor: r.nextCursor } : {}) };
        }).catch((err: Error) => {
          this.log(`tempa mcp: ${upstream.name} tools/list failed: ${err.message}`);
          return [] as Tool[];
        });
        for (const tool of list) {
          if (upstream.allows(tool.name))
            tools.push({ ...tool, name: exposedName(upstream.name, tool.name) });
        }
      }
      for (const [name, why] of this.notConnected) tools.push(...signInTools(this.upstreams.get(name), why));
      return { tools };
    });

    this.server.setRequestHandler(CallToolRequestSchema, async (request) => {
      await this.ready;
      if (request.params.name === WORK_ITEM_TOOL.name && this.options.workRepo)
        return this.workItem(this.options.workRepo, request.params.arguments ?? {});
      if (request.params.name === "work_step" && this.options.workRepo)
        return this.workStep(this.options.workRepo, request.params.arguments ?? {});
      const parts = splitName(request.params.name);
      if (!parts) throw new McpError(ErrorCode.InvalidParams, `Unknown tool ${request.params.name}`);
      let connected: { upstream: Upstream; client: Client };
      try {
        connected = await this.one(parts.endpoint);
      } catch (err) {
        // Not signed in to a per-user endpoint (TEMPA-283): a tool error the agent shows, with the link.
        const why = this.notConnected.get(parts.endpoint);
        if (!why) throw err;
        return { isError: true, content: [{ type: "text", text: why.message }] };
      }
      const { upstream, client } = connected;
      if (!upstream.allows(parts.name)) {
        throw new McpError(
          ErrorCode.InvalidParams,
          `Tool ${parts.name} of ${parts.endpoint} is not on your profile's allowlist`,
        );
      }
      return client.callTool({ ...request.params, name: parts.name });
    });

    this.server.setRequestHandler(ListResourcesRequestSchema, async () => {
      await this.ready;
      const resources: Resource[] = [];
      for (const { upstream, client } of await this.connected()) {
        if (!client.getServerCapabilities()?.resources) continue;
        const list = await paginate(async (cursor) => {
          const r = await client.listResources(cursor ? { cursor } : {});
          return { items: r.resources, ...(r.nextCursor ? { nextCursor: r.nextCursor } : {}) };
        }).catch(() => [] as Resource[]);
        for (const r of list) {
          resources.push({
            ...r,
            uri: exposedUri(upstream.name, r.uri),
            name: exposedName(upstream.name, r.name),
          });
        }
      }
      return { resources };
    });

    this.server.setRequestHandler(ReadResourceRequestSchema, async (request) => {
      await this.ready;
      const parts = splitUri(request.params.uri);
      if (!parts) throw new McpError(ErrorCode.InvalidParams, `Unknown resource ${request.params.uri}`);
      const { upstream, client } = await this.one(parts.endpoint);
      const result = await client.readResource({ uri: parts.uri });
      return {
        ...result,
        contents: result.contents.map((c) => ({ ...c, uri: exposedUri(upstream.name, c.uri) })),
      };
    });

    this.server.setRequestHandler(ListPromptsRequestSchema, async () => {
      await this.ready;
      const prompts: Prompt[] = [];
      for (const { upstream, client } of await this.connected()) {
        if (!client.getServerCapabilities()?.prompts) continue;
        const list = await paginate(async (cursor) => {
          const r = await client.listPrompts(cursor ? { cursor } : {});
          return { items: r.prompts, ...(r.nextCursor ? { nextCursor: r.nextCursor } : {}) };
        }).catch(() => [] as Prompt[]);
        for (const p of list) prompts.push({ ...p, name: exposedName(upstream.name, p.name) });
      }
      return { prompts };
    });

    this.server.setRequestHandler(GetPromptRequestSchema, async (request) => {
      await this.ready;
      const parts = splitName(request.params.name);
      if (!parts) throw new McpError(ErrorCode.InvalidParams, `Unknown prompt ${request.params.name}`);
      const { client } = await this.one(parts.endpoint);
      return client.getPrompt({ ...request.params, name: parts.name });
    });
  }

  private workItem(repo: RepoContext, args: Record<string, unknown>) {
    const input = typeof args.ref === "string" ? args.ref : "";
    const title = typeof args.title === "string" && args.title.trim() ? args.title.trim() : undefined;
    const ref = parseRef(input, repo.repo, matchersOf(this.options.profile));
    if (!ref) {
      return {
        isError: true,
        content: [{ type: "text", text: `'${input}' is not an issue URL, a key like ABC-123, or #123` }],
      };
    }
    const work = startWork(this.ctx, repo, ref, title);
    const label = [work.key, work.title, work.url].filter(Boolean).join(" · ");
    return { content: [{ type: "text", text: `Tempa: working on ${label}` }] };
  }

  private workStep(repo: RepoContext, args: Record<string, unknown>) {
    const raw = typeof args.step === "string" ? args.step.trim() : "";
    const ref = parseStep(raw);
    const profile = this.options.profile;
    if (!raw || (profile?.steps && !knownStep(profile, ref))) {
      const names = stepNames(profile);
      return {
        isError: true,
        content: [{ type: "text", text: `'${raw}' is not a step. Steps: ${names.join(", ") || "none"}` }],
      };
    }
    reportStep(this.ctx, repo, ref);
    return { content: [{ type: "text", text: `Tempa: step ${stepLabel(ref)}` }] };
  }

  async close(): Promise<void> {
    await Promise.all([...this.upstreams.values()].map((u) => u.close()));
    await this.server.close();
  }
}
