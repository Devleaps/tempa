// One MCP endpoint of the profile, reached over streamable HTTP with headers from POST /v1/mcp/session.
// The headers (for example an Orq gateway key) live in this process's memory only, never on disk.
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

import { authedRequest } from "../auth.js";
import type { Context, FetchFn } from "../context.js";
import type { Harness, McpEndpoint } from "../generated/index.js";
import { HttpError, serverMessage } from "../http.js";
import { requireLoginForRemote } from "../tenants.js";
import { isSecureUrl } from "../urls.js";
import { VERSION } from "../version.js";
import { NotConnectedError } from "./sign-ins.js";

export interface McpSession {
  endpoint: string;
  url: string;
  headers: Record<string, string>;
  tools: string[] | null;
  expires_in: number;
}

/** Refresh the session this long before it expires. */
const SESSION_MARGIN_MS = 60_000;

export class Upstream {
  private session?: McpSession;
  private expiresAt = 0;
  private client?: Client;
  private connecting?: Promise<Client>;

  constructor(
    private readonly ctx: Context,
    readonly endpoint: McpEndpoint,
    private readonly repo: string | null,
    private readonly fetchFn: FetchFn = (input, init) => fetch(input, init),
    /** The harness that started the proxy, for the control plane's profile (TEMPA-164). */
    private readonly harness: Harness = "claude-code",
  ) {}

  get name(): string {
    return this.endpoint.name;
  }

  /** The tool allowlist: the signed profile's, narrowed further by the server's answer. */
  allows(tool: string): boolean {
    const lists = [this.endpoint.tools ?? null, this.session?.tools ?? null].filter((l): l is string[] =>
      Array.isArray(l),
    );
    return lists.every((l) => l.includes(tool));
  }

  private async freshSession(force = false): Promise<McpSession> {
    if (!force && this.session && this.ctx.now() < this.expiresAt - SESSION_MARGIN_MS) return this.session;
    const request = { endpoint: this.endpoint.name, repo: this.repo, harness: this.harness };
    let body: McpSession;
    try {
      ({ body } = await authedRequest<McpSession>(this.ctx, "/mcp/session", {
        method: "POST",
        headers: { "content-type": "application/json" },
        // `refresh`: the server refused the last token; a per-user endpoint's is renewed (TEMPA-283).
        body: JSON.stringify(force ? { ...request, refresh: true } : request),
        timeoutMs: 10_000,
        // The repo's login (tenant TEMPA-066, control plane TEMPA-113): the endpoint is in its profile. None
        // when strict mode holds the repo back (TEMPA-290): that throws before anything is asked.
        ...requireLoginForRemote(this.ctx, this.repo),
      }));
    } catch (err) {
      // A per-user endpoint the person has not signed in to (TEMPA-283): the proxy shows them the link.
      if (err instanceof HttpError && err.status === 428) {
        const answer = (err.body ?? {}) as { connect_url?: unknown };
        const url = typeof answer.connect_url === "string" ? answer.connect_url : null;
        const message = serverMessage(err.body) ?? `${this.endpoint.name} is not connected for you yet.`;
        throw new NotConnectedError(message, this.endpoint.name, url);
      }
      throw err;
    }
    // The proxy sends the endpoint's credentials there: never over plain http to another host (TEMPA-237).
    if (typeof body?.url !== "string" || !isSecureUrl(body.url))
      throw new Error(
        `MCP endpoint ${this.endpoint.name}: ${String(body?.url)} is not an https URL; not connecting`,
      );
    this.session = body;
    this.expiresAt = this.ctx.now() + (body.expires_in || 3600) * 1000;
    return body;
  }

  /** Every request carries the current session headers; a 401 gets a new session and one retry. */
  private transportFetch = async (input: string | URL, init?: RequestInit): Promise<Response> => {
    const send = async (session: McpSession) => {
      const headers = new Headers(init?.headers);
      for (const [k, v] of Object.entries(session.headers)) headers.set(k, v);
      return this.fetchFn(String(input), { ...init, headers });
    };
    const response = await send(await this.freshSession());
    if (response.status !== 401) return response;
    await response.body?.cancel().catch(() => undefined);
    return send(await this.freshSession(true));
  };

  async connect(): Promise<Client> {
    if (this.client) return this.client;
    this.connecting ??= (async () => {
      const session = await this.freshSession();
      const client = new Client({ name: "tempa-mcp-proxy", version: VERSION });
      const transport = new StreamableHTTPClientTransport(new URL(session.url), {
        fetch: this.transportFetch,
      });
      await client.connect(transport);
      this.client = client;
      return client;
    })();
    try {
      return await this.connecting;
    } finally {
      this.connecting = undefined;
    }
  }

  async close(): Promise<void> {
    await this.client?.close().catch(() => undefined);
    this.client = undefined;
  }
}
