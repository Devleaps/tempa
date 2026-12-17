import { existsSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { authedRequest } from "../auth.js";
import { normalizeEndpoint, resolveEndpoint } from "../config.js";
import type { Context } from "../context.js";
import type { JsonResponse } from "../http.js";
import { HttpError, requestJson } from "../http.js";
import { PackFolderError, filesOf, tarGz } from "../tar.js";

const USAGE =
  "Usage: tempa library publish <dir> [--endpoint URL] [--visibility public|private] [--forbid a,b]\n" +
  "       tempa library publish --partner <dir> [--endpoint URL] [--tenant ID] " +
  "[--visibility partner_clients|private] [--forbid a,b]";
export const OPERATOR_TOKEN_ENV = "TEMPA_OPERATOR_TOKEN";
const OPERATOR_VISIBILITIES = ["public", "private"];
const PARTNER_VISIBILITIES = ["partner_clients", "private"];

interface Issue {
  file: string;
  line: number | null;
  level: string;
  message: string;
}

interface Published {
  pack: string;
  version: string;
  file_count: number;
  visibility: string;
  created: boolean;
}

/**
 * `tempa library publish <dir>` (TEMPA-117): upload a library pack folder to the installation, for its operators
 * only. tempa-api validates it (the issues are printed), stores the version for good and audits it. The
 * operator's Entra access token for tempa-api comes from TEMPA_OPERATOR_TOKEN, never from a flag (it would end
 * up in the shell history); a device login is never an operator.
 *
 * `tempa library publish --partner <dir>` (TEMPA-169): a partner's partner_admin publishes a pack for the
 * partner's clients with their own device login (`tempa login`, the partner tenant's; `--tenant` picks it when
 * the device has several), no operator token.
 */
export async function library(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["endpoint", "visibility", "forbid", "partner", "tenant"]);
  const partner = args.options.partner === true;
  if (args.options.partner !== undefined && !partner) throw new UsageError("--partner takes no value");
  const [sub, dir, ...rest] = args.positionals;
  if (sub !== "publish" || dir === undefined || rest.length) throw new UsageError(USAGE);
  const visibility = stringOption(args, "visibility");
  const allowed = partner ? PARTNER_VISIBILITIES : OPERATOR_VISIBILITIES;
  if (visibility !== undefined && !allowed.includes(visibility))
    throw new UsageError(`--visibility is ${allowed.join(" or ")}`);
  const tenant = stringOption(args, "tenant");
  if (tenant !== undefined && !partner) throw new UsageError("--tenant is for --partner");
  const token = ctx.env[OPERATOR_TOKEN_ENV]?.trim();
  if (!partner && !token) {
    ctx.io.stderr(
      `tempa: publishing a library pack is for the installation's operators: set ${OPERATOR_TOKEN_ENV} to your ` +
        "Entra access token for tempa-api, or publish your partner tenant's pack with --partner (docs/library.md)",
    );
    return 1;
  }
  const root = resolve(ctx.cwd, dir);
  if (!existsSync(root) || !statSync(root).isDirectory() || !existsSync(join(root, "pack.yaml"))) {
    ctx.io.stderr(`tempa: ${dir} is not a pack folder (no pack.yaml)`);
    return 1;
  }
  let archive: Uint8Array;
  try {
    archive = tarGz(filesOf(root));
  } catch (err) {
    if (!(err instanceof PackFolderError)) throw err;
    ctx.io.stderr(`tempa: ${err.message}`);
    return 1;
  }
  const flag = stringOption(args, "endpoint");
  const query = new URLSearchParams();
  if (visibility) query.set("visibility", visibility);
  for (const word of (stringOption(args, "forbid") ?? "").split(","))
    if (word.trim()) query.append("forbid", word.trim());
  const qs = query.toString();
  // Relative to the API's /v1 (a device login's api_url ends with it).
  const path = `/${partner ? "partner" : "operator"}/library/packs${qs ? `?${qs}` : ""}`;
  const upload = { method: "POST", body: archive, timeoutMs: 60_000 } as const;
  try {
    let response: JsonResponse<Published>;
    if (partner) {
      const endpoint = flag ? normalizeEndpoint(flag) : undefined;
      response = await authedRequest<Published>(ctx, path, {
        ...upload,
        headers: { "content-type": "application/gzip" },
        tenant,
        endpoint,
      });
    } else {
      const endpoint = flag ? normalizeEndpoint(flag) : resolveEndpoint(ctx).endpoint;
      response = await requestJson<Published>(ctx.fetch, `${endpoint}/v1${path}`, {
        ...upload,
        headers: { authorization: `Bearer ${token}`, "content-type": "application/gzip" },
      });
    }
    const { body } = response;
    ctx.io.stdout(
      body.created
        ? `Published ${body.pack} ${body.version} (${body.file_count} files, ${body.visibility}).`
        : `${body.pack} ${body.version} is published already with these files; nothing changed.`,
    );
    return 0;
  } catch (err) {
    if (!(err instanceof HttpError)) throw err;
    const detail = (err.body as { detail?: unknown } | undefined)?.detail;
    if (detail && typeof detail === "object" && "issues" in detail) {
      const { message, issues } = detail as { message: string; issues: Issue[] };
      for (const i of issues)
        ctx.io.stderr(`${i.file}${i.line ? `:${i.line}` : ""}: ${i.level}: ${i.message}`);
      ctx.io.stderr(`tempa: ${message}`);
      return 1;
    }
    throw err;
  }
}
