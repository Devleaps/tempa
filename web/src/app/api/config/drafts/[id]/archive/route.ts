import { NextResponse, type NextRequest } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";

export const dynamic = "force-dynamic";

/**
 * Download a draft's tree as a zip (TEMPA-118): a git tenant commits what a pack subscription's draft made.
 * Read-only; the zip streams from tempa-api through this route with the viewer's token added on the server,
 * and tempa-api checks `config.read`.
 */
export async function GET(_request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) return NextResponse.json({ detail: "signed out" }, { status: 401 });
  const tenant = session?.tenant ? { tenant: session.tenant } : {};
  try {
    const upstream = await createApiClient({ baseUrl: apiUrl(), token, ...tenant }).draftArchive(id);
    const headers = new Headers({
      "content-type": "application/zip",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    });
    const disposition = upstream.headers.get("content-disposition");
    headers.set("content-disposition", disposition ?? 'attachment; filename="tempa-draft.zip"');
    return new NextResponse(upstream.body, { status: 200, headers });
  } catch (err) {
    if (err instanceof ApiError) {
      return NextResponse.json({ detail: err.detail }, { status: err.status || 502 });
    }
    throw err;
  }
}
