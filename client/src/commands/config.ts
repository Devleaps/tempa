import { existsSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { AuthError, authedRequest } from "../auth.js";
import { ConfigError, normalizeEndpoint, resolveEndpoint } from "../config.js";
import type { Context } from "../context.js";
import type { JsonResponse, RequestOptions } from "../http.js";
import { HttpError, NetworkError, requestJson, serverMessage } from "../http.js";
import { PackFolderError, filesOf, tarGz } from "../tar.js";

const USAGE =
  "Usage: tempa config validate [DIR] [--endpoint URL] [--tenant ID]\n" +
  "       tempa config diff [DIR] [--endpoint URL] [--tenant ID]\n" +
  "       tempa config push [DIR] [--draft] [--title T] [--endpoint URL] [--tenant ID]\n" +
  "       tempa config token create --name NAME [--days N] | token list | token revoke ID";

/** The CI's config token (TEMPA-083), from the environment only: a flag would end up in logs and history. */
export const CONFIG_TOKEN_ENV = "TEMPA_CONFIG_TOKEN";
/** The control plane for a CI job, which has no ~/.tempa; `--endpoint` wins. */
export const ENDPOINT_ENV = "TEMPA_ENDPOINT";

/** Exit codes for CI. */
export const EXIT = { ok: 0, invalid: 1, usage: 2, unavailable: 3 } as const;

interface Issue {
  file: string | null;
  line: number | null;
  level: string;
  message: string;
}

interface FileDiff {
  path: string;
  status: "added" | "removed" | "changed";
  diff?: string | null;
}

interface Check {
  valid: boolean;
  errors: number;
  issues: Issue[];
  files_count: number;
  against: { ref: string | null } | null;
  summary: { added: number; removed: number; changed: number };
  files: FileDiff[];
  semantic: Record<string, unknown> | null;
}

interface Draft {
  id: string;
  title: string;
  valid: boolean;
  issues: Issue[];
  publish?: { allowed: boolean; action: string | null; reason: string | null };
}

interface Published {
  version?: { id: string; ref: string | null; status: string } | null;
}

/** How the command reaches tempa-api: the CI's config token, or this device's login. */
type Caller = <T>(path: string, options: RequestOptions) => Promise<JsonResponse<T>>;

function caller(ctx: Context, args: ParsedArgs): Caller {
  const flag = stringOption(args, "endpoint") ?? ctx.env[ENDPOINT_ENV]?.trim() ?? undefined;
  const tenant = stringOption(args, "tenant");
  const token = ctx.env[CONFIG_TOKEN_ENV]?.trim();
  if (token) {
    const endpoint = flag ? normalizeEndpoint(flag) : resolveEndpoint(ctx).endpoint;
    return <T>(path: string, options: RequestOptions) =>
      requestJson<T>(ctx.fetch, `${endpoint}/v1${path}`, {
        ...options,
        headers: {
          ...options.headers,
          authorization: `Bearer ${token}`,
          ...(tenant ? { "x-tempa-tenant": tenant } : {}),
        },
      });
  }
  const endpoint = flag ? normalizeEndpoint(flag) : undefined;
  return <T>(path: string, options: RequestOptions) =>
    authedRequest<T>(ctx, path, { ...options, tenant, endpoint });
}

/** The config folder as a tar.gz: DIR (default the current directory) must hold tenant.yaml. */
function packageOf(ctx: Context, dir: string | undefined): Uint8Array {
  const root = resolve(ctx.cwd, dir ?? ".");
  if (!existsSync(root) || !statSync(root).isDirectory() || !existsSync(join(root, "tenant.yaml")))
    throw new UsageError(`${dir ?? "."} is not a config folder (no tenant.yaml)`);
  try {
    return tarGz(filesOf(root));
  } catch (err) {
    if (err instanceof PackFolderError) throw new UsageError(err.message.replace("a pack", "a config"));
    throw err;
  }
}

function printIssues(ctx: Context, issues: Issue[]): void {
  for (const i of issues)
    ctx.io.stderr(`${i.file ?? "(config)"}${i.line ? `:${i.line}` : ""}: ${i.level}: ${i.message}`);
}

const UPLOAD = {
  method: "POST",
  headers: { "content-type": "application/gzip" },
  timeoutMs: 120_000,
} as const;

async function check(call: Caller, archive: Uint8Array): Promise<Check> {
  return (await call<Check>("/config/uploads/check", { ...UPLOAD, body: archive })).body;
}

function summaryLine(result: Check): string {
  const { added, removed, changed } = result.summary;
  const against = result.against?.ref ? `live ${result.against.ref.slice(0, 12)}` : "an empty config";
  return `${changed} changed, ${added} added, ${removed} removed against ${against}`;
}

async function validate(ctx: Context, call: Caller, archive: Uint8Array): Promise<number> {
  const result = await check(call, archive);
  printIssues(ctx, result.issues);
  if (!result.valid) {
    ctx.io.stderr(`tempa: the config is not valid (${result.errors} error${result.errors === 1 ? "" : "s"})`);
    return EXIT.invalid;
  }
  ctx.io.stdout(`The config is valid (${result.files_count} files; ${summaryLine(result)}).`);
  return EXIT.ok;
}

async function diff(ctx: Context, call: Caller, archive: Uint8Array): Promise<number> {
  const result = await check(call, archive);
  for (const file of result.files) {
    if (file.diff) ctx.io.stdout(file.diff.trimEnd());
    else ctx.io.stdout(`${file.status}: ${file.path}`);
  }
  if (result.semantic) ctx.io.stdout(`\nWhat changes:\n${JSON.stringify(result.semantic, null, 2)}`);
  ctx.io.stdout(summaryLine(result));
  printIssues(ctx, result.issues);
  if (!result.valid) {
    ctx.io.stderr(`tempa: the config is not valid (${result.errors} errors)`);
    return EXIT.invalid;
  }
  return EXIT.ok;
}

async function push(ctx: Context, call: Caller, archive: Uint8Array, args: ParsedArgs): Promise<number> {
  const draftOnly = args.options.draft === true;
  if (args.options.draft !== undefined && !draftOnly) throw new UsageError("--draft takes no value");
  const title = stringOption(args, "title");
  const query = new URLSearchParams({ filename: "config.tar.gz" });
  if (title) query.set("title", title);
  const draft = (await call<Draft>(`/config/uploads?${query.toString()}`, { ...UPLOAD, body: archive })).body;
  printIssues(ctx, draft.issues);
  if (!draft.valid) {
    ctx.io.stderr(
      `tempa: the config is not valid; draft ${draft.id} keeps it for review, nothing was published`,
    );
    return EXIT.invalid;
  }
  if (draftOnly) {
    ctx.io.stdout(`Draft ${draft.id} "${draft.title}" is ready to review and publish in Tempa.`);
    return EXIT.ok;
  }
  const published = await call<Published>(`/config/drafts/${encodeURIComponent(draft.id)}/publish`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: "{}",
    timeoutMs: 120_000,
  });
  const version = published.body.version;
  ctx.io.stdout(`Published: version ${version?.ref ?? version?.id ?? "?"} is ${version?.status ?? "live"}.`);
  return EXIT.ok;
}

interface TokenMeta {
  id: string;
  name: string;
  prefix: string;
  state: string;
  expires_at: string;
  last_used_at: string | null;
}

async function token(ctx: Context, args: ParsedArgs, rest: string[]): Promise<number> {
  const [action, id] = rest;
  const tenant = stringOption(args, "tenant");
  const flag = stringOption(args, "endpoint");
  const endpoint = flag ? normalizeEndpoint(flag) : undefined;
  const asOwner = <T>(path: string, options: RequestOptions = {}) =>
    authedRequest<T>(ctx, path, { ...options, tenant, endpoint });
  if (action === "create") {
    const name = stringOption(args, "name");
    if (!name) throw new UsageError("tempa config token create needs --name");
    const days = stringOption(args, "days");
    const body = { name, ...(days ? { expires_in_days: Number(days) } : {}) };
    const created = await asOwner<{ token: string; config_token: TokenMeta }>("/tenant/config-tokens", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    const meta = created.body.config_token;
    ctx.io.stderr(
      `Config token ${meta.name} (expires ${meta.expires_at.slice(0, 10)}). Store it now as the CI secret ` +
        `${CONFIG_TOKEN_ENV}: it is not shown again.`,
    );
    ctx.io.stdout(created.body.token);
    return EXIT.ok;
  }
  if (action === "list" && id === undefined) {
    const listed = await asOwner<{ tokens: TokenMeta[] }>("/tenant/config-tokens");
    for (const t of listed.body.tokens)
      ctx.io.stdout(
        `${t.id}  ${t.name}  ${t.prefix}…  ${t.state}  expires ${t.expires_at.slice(0, 10)}` +
          `  last used ${t.last_used_at?.slice(0, 10) ?? "never"}`,
      );
    return EXIT.ok;
  }
  if (action === "revoke" && id !== undefined) {
    await asOwner(`/tenant/config-tokens/${encodeURIComponent(id)}/revoke`, { method: "POST" });
    ctx.io.stdout(`Config token ${id} is revoked.`);
    return EXIT.ok;
  }
  throw new UsageError(USAGE);
}

/**
 * `tempa config validate|diff|push [DIR]` (TEMPA-083): check and publish a config folder from CI on any Git host.
 * The validator lives in tempa-api (Python, `tempa_config`), so the folder goes there as a tar.gz: validate and
 * diff never make a draft (`POST /v1/config/uploads/check`); push makes one (`POST /v1/config/uploads`) and
 * publishes it unless `--draft`. In CI the credential is a config token in TEMPA_CONFIG_TOKEN (made by a platform
 * owner with `tempa config token create`); elsewhere this device's login. Exit codes: 0 ok, 1 the config is
 * invalid or the push was refused, 2 usage, 3 Tempa could not be reached or refused the credential.
 */
export async function config(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["endpoint", "tenant", "draft", "title", "name", "days"]);
  const [sub, ...rest] = args.positionals;
  try {
    if (sub === "token") return await token(ctx, args, rest);
    if (!sub || !["validate", "diff", "push"].includes(sub) || rest.length > 1) throw new UsageError(USAGE);
    if (sub !== "push" && (args.options.draft !== undefined || args.options.title !== undefined))
      throw new UsageError("--draft and --title are for push");
    const archive = packageOf(ctx, rest[0]);
    const call = caller(ctx, args);
    if (sub === "validate") return await validate(ctx, call, archive);
    if (sub === "diff") return await diff(ctx, call, archive);
    return await push(ctx, call, archive, args);
  } catch (err) {
    return failure(ctx, err);
  }
}

function failure(ctx: Context, err: unknown): number {
  if (err instanceof UsageError) throw err;
  if (err instanceof HttpError) {
    const detail = (err.body as { detail?: unknown } | undefined)?.detail;
    if (detail && typeof detail === "object" && "issues" in detail) {
      const { message, issues } = detail as { message: string; issues: Issue[] };
      printIssues(ctx, issues);
      ctx.io.stderr(`tempa: ${message}`);
      return EXIT.invalid;
    }
    const message = serverMessage(err.body) ?? err.message;
    ctx.io.stderr(`tempa: ${message}`);
    // The config or the push was refused (invalid package, a git-mode tenant, a conflict): fix the config.
    if ([409, 413, 415, 422].includes(err.status)) return EXIT.invalid;
    return EXIT.unavailable;
  }
  if (err instanceof NetworkError || err instanceof AuthError || err instanceof ConfigError) {
    ctx.io.stderr(`tempa: ${err.message}`);
    return EXIT.unavailable;
  }
  throw err;
}
