import { mkdtempSync, realpathSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect } from "vitest";

import { writeUserConfig } from "../src/config.js";
import type { Context, FetchFn } from "../src/context.js";
import { credentialsFromTokens, saveCredentials } from "../src/credentials.js";
import type { Profile } from "../src/generated/index.js";
import { normalizeRemote } from "../src/repo.js";
import { makeProfile } from "./profiles.js";

/** Log `ctx` in to `cp` without running the device flow. */
export function seedLogin(ctx: TestContext, cp: FakeControlPlane, tenant?: string): void {
  saveCredentials(
    ctx,
    credentialsFromTokens(ctx, cp.issueTokens(tenant), {
      endpoint: cp.endpoint,
      api_url: `${cp.endpoint}/v1`,
      token_endpoint: `${cp.endpoint}/v1/device/token`,
    }),
    { makeDefault: tenant === undefined },
  );
  writeUserConfig(ctx, { endpoint: cp.endpoint });
}

export function tempDir(prefix = "tempa-test-"): string {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  // Windows' temp folder can be a short 8.3 name (RUNNER~1) that git reports in full (TEMPA-115).
  return process.platform === "win32" ? realpathSync.native(dir) : dir;
}

/** A file's POSIX mode; Windows has none (TEMPA-115), so there the check is skipped. */
export function expectMode(path: string, mode: number): void {
  if (process.platform === "win32") return;
  expect(statSync(path).mode & 0o777).toBe(mode);
}

export interface TestContext extends Context {
  out: string[];
  err: string[];
  opened: string[];
  clock: { now: number };
}

export function testContext(overrides: Partial<Context> = {}): TestContext {
  const root = tempDir();
  const out: string[] = [];
  const err: string[] = [];
  const opened: string[] = [];
  const clock = { now: Date.parse("2026-10-17T12:00:00Z") };
  const ctx: TestContext = {
    io: { stdout: (l) => out.push(l), stderr: (l) => err.push(l) },
    // Hooks never run the real `claude auth status` or read the machine's managed settings in tests.
    env: {
      TEMPA_SKIP_CLAUDE_AUTH_STATUS: "1",
      TEMPA_CLAUDE_MANAGED_SETTINGS: join(root, "claude-managed", "managed-settings.json"),
      // Nor Codex's system requirements (TEMPA-195).
      TEMPA_CODEX_REQUIREMENTS: join(root, "codex-managed", "requirements.toml"),
    },
    home: join(root, "home"),
    tempaHome: join(root, "home", ".tempa"),
    managedConfigPath: join(root, "managed", "config.json"),
    cwd: root,
    platform: "linux",
    fetch: () => Promise.reject(new TypeError("fetch failed", { cause: { code: "ECONNREFUSED" } })),
    now: () => clock.now,
    sleep: async (ms) => {
      clock.now += ms;
    },
    openUrl: (url) => opened.push(url),
    readStdin: async () => "",
    out,
    err,
    opened,
    clock,
    ...overrides,
  };
  return ctx;
}

export interface FakeRequest {
  method: string;
  url: URL;
  headers: Headers;
  body: string;
  form: URLSearchParams;
}

export type FakeHandler = (req: FakeRequest) => {
  status?: number;
  json?: unknown;
  /** A binary answer instead of JSON (a policy module). */
  bytes?: Uint8Array;
  headers?: Record<string, string>;
};

/** A fetch that routes to handlers by "METHOD /path", recording every call. */
export function fakeFetch(routes: Record<string, FakeHandler>, calls: FakeRequest[] = []): FetchFn {
  return async (input, init) => {
    const url = new URL(input);
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? init.body : "";
    const req: FakeRequest = {
      method,
      url,
      headers: new Headers(init?.headers),
      body,
      form: new URLSearchParams(body),
    };
    calls.push(req);
    const handler = routes[`${method} ${url.pathname}`];
    if (!handler) return new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 });
    const res = handler(req);
    if (res.bytes) {
      return new Response(res.bytes, {
        status: res.status ?? 200,
        headers: { "content-type": "application/octet-stream", ...res.headers },
      });
    }
    return new Response(res.json === undefined ? "" : JSON.stringify(res.json), {
      status: res.status ?? 200,
      headers: { "content-type": "application/json", ...res.headers },
    });
  };
}

export const ENDPOINT = "https://tempa.example.test";

export function discoveryDoc(endpoint = ENDPOINT, keys: unknown[] = []) {
  return {
    issuer: endpoint,
    api_version: "v1",
    api_url: `${endpoint}/v1`,
    web_url: endpoint,
    mcp_url: `${endpoint}/mcp`,
    otel_endpoint: `${endpoint}/otel`,
    device_authorization_endpoint: `${endpoint}/v1/device/code`,
    token_endpoint: `${endpoint}/v1/device/token`,
    signing_keys: keys,
    cli: { latest_version: "0.1.0", package: "@devleaps/tempa" },
  };
}

/** A control plane with the device flow, rotating refresh tokens, /v1/me and revocation. */
export class FakeControlPlane {
  calls: FakeRequest[] = [];
  pendingPolls = 2;
  slowDownOnce = false;
  revoked = false;
  issued = 0;
  accessTtl = 3600;
  /** access token -> expiry (ms) */
  access = new Map<string, number>();
  refresh = new Map<string, "live" | "used">();
  extra: Record<string, FakeHandler> = {};
  /** Routes without the device-token check (OTLP ingest uses telemetry tokens). */
  open: Record<string, FakeHandler> = {};

  constructor(
    private readonly clock: { now: number },
    readonly endpoint = ENDPOINT,
    public keys: unknown[] = [],
  ) {}

  /** New signing keys vouched for by older ones (TEMPA-237), as the discovery document lists them. */
  endorsements: unknown[] = [];
  /** The tenant a plain login lands in (the sign-in's own), and every tenant the person belongs to. */
  tenant = "devleaps";
  memberOf = ["devleaps"];
  /** Normalised remotes each tenant registered (GET /v1/repos/resolve). */
  registries: Record<string, string[]> = {};
  /** Tenants whose strict mode for unregistered repos is on (TEMPA-290, `strict_repos` in the resolve answer). */
  strictTenants = new Set<string>();
  /** access or refresh token -> the tenant it is for */
  tokenTenants = new Map<string, string>();
  /** Answer like a control plane from before TEMPA-066: no `tenant` in token responses. */
  legacy = false;

  issueTokens(tenant: string = this.tenant) {
    this.issued += 1;
    const access = `at-${this.issued}`;
    const refresh = `trt_${this.issued}`;
    this.access.set(access, this.clock.now + this.accessTtl * 1000);
    this.refresh.set(refresh, "live");
    this.tokenTenants.set(access, tenant);
    this.tokenTenants.set(refresh, tenant);
    return {
      access_token: access,
      token_type: "Bearer",
      expires_in: this.accessTtl,
      refresh_token: refresh,
      device_id: tenant === this.tenant ? "dev-1" : `dev-${tenant}`,
      ...(this.legacy ? {} : { tenant }),
      user: { id: `u-${tenant}`, email: "dev@example.com", name: "Dev" },
    };
  }

  /**
   * A profile as tempa-api signs it for this request (TEMPA-237): the caller's tenant and the repo asked about,
   * so the CLI's binding check passes.
   */
  profileFor(req: FakeRequest, overrides: Partial<Profile> = {}): Profile {
    const tenant = this.tenantOf(req);
    const repo = normalizeRemote(req.url.searchParams.get("repo"));
    return makeProfile(this.clock.now, {
      tenant: { id: tenant, name: tenant },
      repo,
      ...overrides,
    });
  }

  /** The tenant of the bearer token of a request. */
  tenantOf(req: FakeRequest): string {
    return this.tokenTenants.get((req.headers.get("authorization") ?? "").replace(/^Bearer /, "")) ?? "?";
  }

  /** 401 like tempa-api's bearer check, or undefined when the token is fine. */
  checkBearer(req: FakeRequest) {
    const token = (req.headers.get("authorization") ?? "").replace(/^Bearer /, "");
    if (this.revoked) {
      return {
        status: 401,
        json: {
          detail: "This device was revoked by an admin on 2026-10-17. Run 'tempa login' to connect it again.",
        },
      };
    }
    const exp = this.access.get(token);
    if (exp === undefined) return { status: 401, json: { detail: "invalid device token: bad token" } };
    if (exp <= this.clock.now)
      return { status: 401, json: { detail: "invalid device token: Signature has expired" } };
    return undefined;
  }

  fetch: FetchFn = (input, init) =>
    fakeFetch(
      {
        "GET /.well-known/tempa.json": () => ({
          json: { ...discoveryDoc(this.endpoint, this.keys), key_endorsements: this.endorsements },
        }),
        "POST /v1/device/code": () => ({
          json: {
            device_code: "tdc_1",
            user_code: "ABCD-EFGH",
            verification_uri: `${this.endpoint}/device`,
            verification_uri_complete: `${this.endpoint}/device?user_code=ABCD-EFGH`,
            expires_in: 600,
            interval: 5,
          },
        }),
        "POST /v1/device/token": (req) => {
          const grant = req.form.get("grant_type");
          if (grant === "urn:ietf:params:oauth:grant-type:device_code") {
            if (this.slowDownOnce) {
              this.slowDownOnce = false;
              return { status: 400, json: { error: "slow_down", error_description: "poll slower" } };
            }
            if (this.pendingPolls > 0) {
              this.pendingPolls -= 1;
              return { status: 400, json: { error: "authorization_pending", error_description: "waiting" } };
            }
            const wanted = this.legacy ? null : req.form.get("tenant");
            if (wanted && !this.memberOf.includes(wanted)) {
              return {
                status: 400,
                json: {
                  error: "access_denied",
                  error_description: `you are not a member of tenant ${wanted}; ask one of its admins for an invite`,
                },
              };
            }
            return { json: this.issueTokens(wanted ?? this.tenant) };
          }
          if (grant === "refresh_token") {
            const raw = req.form.get("refresh_token") ?? "";
            if (this.revoked) {
              return {
                status: 401,
                json: {
                  error: "invalid_grant",
                  error_description:
                    "This device was revoked by an admin on 2026-10-17. Run 'tempa login' to connect it again.",
                },
              };
            }
            const state = this.refresh.get(raw);
            if (state !== "live") {
              this.refresh.clear();
              return {
                status: 401,
                json: { error: "invalid_grant", error_description: "refresh token was already used" },
              };
            }
            this.refresh.set(raw, "used");
            return { json: this.issueTokens(this.tokenTenants.get(raw)) };
          }
          return { status: 400, json: { error: "unsupported_grant_type" } };
        },
        "GET /v1/me": (req) =>
          this.checkBearer(req) ?? {
            json: {
              user_id: "u-1",
              email: "dev@example.com",
              name: "Dev",
              tenant: this.tokenTenants.get((req.headers.get("authorization") ?? "").slice(7)) ?? "devleaps",
              default_node: "team-platform",
              roles: [],
            },
          },
        "GET /v1/me/tenants": (req) => {
          if (this.legacy) return { status: 404, json: { detail: "Not Found" } };
          const current = this.tenantOf(req);
          return (
            this.checkBearer(req) ?? {
              json: {
                current,
                signin: this.tenant,
                tenants: this.memberOf.map((id) => ({
                  id,
                  name: id.toUpperCase(),
                  roles: ["developer"],
                  current: id === current,
                  signin: id === this.tenant,
                })),
              },
            }
          );
        },
        "GET /v1/repos/resolve": (req) => {
          if (this.legacy) return { status: 404, json: { detail: "Not Found" } };
          const tenant = this.tenantOf(req);
          const repo = normalizeRemote(req.url.searchParams.get("remote"));
          const registered = !!repo && (this.registries[tenant] ?? []).includes(repo);
          const node = registered ? "team" : null;
          const strict_repos = this.strictTenants.has(tenant);
          return this.checkBearer(req) ?? { json: { tenant, repo, registered, node, strict_repos } };
        },
        ...this.open,
        ...Object.fromEntries(
          Object.entries(this.extra).map(([k, h]) => [
            k,
            (req: FakeRequest) => this.checkBearer(req) ?? h(req),
          ]),
        ),
      },
      this.calls,
    )(input, init);
}

/** What POST /v1/telemetry/token answers; `n` makes the token unique. */
export function telemetryTokenBody(
  now: number,
  n = 1,
  telemetry = { enabled: true, log_prompts: false, log_tool_details: false },
) {
  return {
    token: `ttk-${n}`,
    expires_at: new Date(now + 3600_000).toISOString(),
    otel_endpoint: `${ENDPOINT}/v1/otlp`,
    headers: { Authorization: `Bearer ttk-${n}` },
    telemetry,
  };
}
