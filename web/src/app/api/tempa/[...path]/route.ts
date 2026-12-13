import { NextResponse, type NextRequest } from "next/server";
import { getAccessToken, getSession } from "@/lib/auth";
import { BFF_PREFIX, MAX_UPLOAD_BYTES, forward, isUploadCall } from "@/lib/bff";
import { apiUrl } from "@/lib/env";
import { requestOrigin } from "@/lib/origin";

export const dynamic = "force-dynamic";

/** The BFF proxy for client components: see lib/bff.ts. The middleware has already renewed the token. */
async function handle(request: NextRequest): Promise<NextResponse> {
  const path = request.nextUrl.pathname.slice(BFF_PREFIX.length);
  // A config package (TEMPA-082) is a file's bytes; a declared size over the limit is refused unread.
  const upload = request.method !== "GET" && isUploadCall(request.method, path);
  if (upload && Number(request.headers.get("content-length") ?? 0) > MAX_UPLOAD_BYTES) {
    return NextResponse.json(
      { detail: `the file is larger than ${MAX_UPLOAD_BYTES / 1024 / 1024} MiB` },
      { status: 413, headers: { "cache-control": "no-store" } },
    );
  }
  const result = await forward(
    {
      method: request.method,
      path,
      search: request.nextUrl.search,
      origin: request.headers.get("origin"),
      contentType: request.headers.get("content-type"),
      body:
        request.method === "GET"
          ? null
          : upload
            ? new Uint8Array(await request.arrayBuffer())
            : await request.text(),
    },
    {
      apiBase: apiUrl(),
      token: await getAccessToken(),
      tenant: (await getSession())?.tenant ?? null,
      expectedOrigin: requestOrigin(request),
    },
  );
  return NextResponse.json(result.body, { status: result.status, headers: { "cache-control": "no-store" } });
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const PATCH = handle;
export const DELETE = handle;
