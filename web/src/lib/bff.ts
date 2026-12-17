/**
 * The BFF proxy (`/api/tempa/<api path>`, TEMPA-064): how client components reach tempa-api without ever
 * holding a token. The browser calls this app with its session cookie; the route handler adds the access
 * token on the server and forwards the request.
 *
 * It forwards only calls in `API_CALLS` marked `browser`, rebuilt from the registry (method, path template,
 * one segment per parameter, only the query parameters the call names in `query`), so it can never be used
 * to reach anything else on tempa-api. A request that changes something must come from this app's own
 * origin (the `Origin` header, on top of the SameSite=Lax session cookie) and carry JSON; a call marked
 * `upload` (a config package, TEMPA-082) carries a file's bytes instead, at most `MAX_UPLOAD_BYTES`, with an
 * archive or octet-stream content type. tempa-api still checks every call against the person's roles (and
 * the operator calls against `TEMPA_OPERATORS`).
 *
 * The tenant the person chose in the switcher (TEMPA-066) travels with every call as `X-Tempa-Tenant`, taken
 * from the signed session cookie; tempa-api checks the person belongs to it.
 */
import { API_CALLS, TENANT_HEADER, buildPath, matchCall, type ApiCall } from "./api";

export const BFF_PREFIX = "/api/tempa";

/** A config package's size limit, as tempa-api's (`archive.MAX_ARCHIVE_BYTES`); next.config.ts lets the
 * middleware pass bodies this large. */
export const MAX_UPLOAD_BYTES = 50 * 1024 * 1024;

/** The content types an upload may carry; tempa-api tells zip from tar.gz by the bytes themselves. */
export const UPLOAD_TYPES: readonly string[] = [
  "application/zip",
  "application/x-zip-compressed",
  "application/gzip",
  "application/x-gzip",
  "application/octet-stream",
];

export interface BffRequest {
  method: string;
  /** The API path, without the `/api/tempa` prefix, for example /v1/nodes/team-data/members. */
  path: string;
  /** The query string as the browser sent it (`?confirm=acme`); only the call's `query` names pass. */
  search?: string;
  origin: string | null;
  contentType: string | null;
  /** JSON text, or a file's bytes for an `upload` call. */
  body: string | Uint8Array<ArrayBuffer> | null;
}

/** Whether the request is a registered `upload` call: the route handler then reads its body as bytes. */
export function isUploadCall(method: string, path: string): boolean {
  const match = matchCall(method, path);
  return Boolean(match && (API_CALLS[match.name] as ApiCall).upload);
}

export interface BffContext {
  apiBase: string;
  token: string | null;
  /** The tenant the session works in (TEMPA-066), forwarded as `X-Tempa-Tenant`. */
  tenant?: string | null;
  /** This app's public origin; a changing request must come from it. */
  expectedOrigin: string;
  fetch?: typeof fetch;
}

export interface BffResponse {
  status: number;
  body: unknown;
}

const refuse = (status: number, detail: string): BffResponse => ({ status, body: { detail } });

export async function forward(request: BffRequest, context: BffContext): Promise<BffResponse> {
  const match = matchCall(request.method, request.path);
  if (!match || !(API_CALLS[match.name] as ApiCall).browser) {
    return refuse(404, "not a call this app makes from the browser");
  }
  const call = API_CALLS[match.name] as ApiCall;
  const changes = request.method !== "GET";
  if (changes && request.origin !== context.expectedOrigin) {
    return refuse(403, "cross-site request refused");
  }
  const type = request.contentType?.split(";")[0]?.trim().toLowerCase() ?? "";
  if (call.upload) {
    if (!UPLOAD_TYPES.includes(type) || !(request.body instanceof Uint8Array)) {
      return refuse(415, "send a .zip or .tar.gz file");
    }
    if (request.body.byteLength > MAX_UPLOAD_BYTES) {
      return refuse(413, `the file is larger than ${MAX_UPLOAD_BYTES / 1024 / 1024} MiB`);
    }
  } else if (changes && request.body && (typeof request.body !== "string" || type !== "application/json")) {
    return refuse(415, "send JSON");
  }
  if (!context.token) return refuse(401, "signed out");

  const headers: Record<string, string> = {
    authorization: `Bearer ${context.token}`,
    accept: "application/json",
  };
  if (context.tenant) headers[TENANT_HEADER] = context.tenant;
  if (changes && request.body) headers["content-type"] = call.upload ? type : "application/json";
  const allowed = call.query ?? [];
  const given = new URLSearchParams(request.search ?? "");
  const query = Object.fromEntries(allowed.map((name) => [name, given.get(name)]));
  let response: Response;
  try {
    const url = `${context.apiBase}${buildPath(match.name, match.params, query)}`;
    response = await (context.fetch ?? fetch)(url, {
      method: request.method,
      headers,
      body: changes && request.body ? request.body : undefined,
      cache: "no-store",
    });
  } catch {
    return refuse(502, "tempa-api could not be reached");
  }
  const body: unknown = await response.json().catch(() => null);
  return { status: response.status, body };
}
