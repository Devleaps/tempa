import { NextResponse } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { BRAND_IMAGE_TYPES, isBrandAsset, isTenantSlug } from "@/lib/branding";
import { apiUrl } from "@/lib/env";

export const dynamic = "force-dynamic";

const CACHE = "public, max-age=300";

function notFound(): NextResponse {
  return NextResponse.json(
    { detail: "no such image" },
    { status: 404, headers: { "cache-control": "no-store" } },
  );
}

/**
 * One image of a tenant's branding (#676) from this app's own origin, so the page's `img-src 'self'` stays as it
 * is. Public: the sign-in page shows a client's logo before anyone signs in. Passed on only as PNG or WebP (what
 * tempa-api stored after checking the bytes), with `nosniff`, a short public cache and tempa-api's ETag.
 */
export async function GET(
  request: Request,
  { params }: { params: Promise<{ tenant: string; asset: string }> },
) {
  const { tenant, asset } = await params;
  if (!isTenantSlug(tenant) || !isBrandAsset(asset)) return notFound();
  let upstream: Response;
  try {
    upstream = await createApiClient({ baseUrl: apiUrl() }).brandingAsset(tenant, asset);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return notFound();
    return NextResponse.json({ detail: "the image could not be loaded" }, { status: 502 });
  }
  const type = (upstream.headers.get("content-type") ?? "").split(";")[0]?.trim() ?? "";
  if (!(BRAND_IMAGE_TYPES as readonly string[]).includes(type)) return notFound();
  const etag = upstream.headers.get("etag");
  const headers = new Headers({
    "content-type": type,
    "cache-control": CACHE,
    "x-content-type-options": "nosniff",
    "content-disposition": "inline",
  });
  if (etag) headers.set("etag", etag);
  if (etag && request.headers.get("if-none-match") === etag)
    return new NextResponse(null, { status: 304, headers });
  return new NextResponse(await upstream.arrayBuffer(), { status: 200, headers });
}
