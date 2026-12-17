import { NextResponse } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";

export const dynamic = "force-dynamic";

const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/**
 * Download one decision trail (#678) as JSON, the viewer's token added on the server: the trail's metadata, the
 * hash chain check and every segment with its redacted records. tempa-api checks `decision_trail.read` on the
 * tenant node (auditors and platform owners of the whole tenant) and the plan, and records the read.
 */
export async function GET(request: Request) {
  const id = new URL(request.url).searchParams.get("id") ?? "";
  if (!ID.test(id)) return NextResponse.json({ detail: "no such decision trail" }, { status: 404 });
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) return NextResponse.json({ detail: "signed out" }, { status: 401 });
  const tenant = session?.tenant ? { tenant: session.tenant } : {};
  try {
    const upstream = await createApiClient({ baseUrl: apiUrl(), token, ...tenant }).decisionTrailExport(id);
    const headers = new Headers({
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      "content-type": "application/json; charset=utf-8",
      "content-disposition": `attachment; filename="decision-trail-${id}.json"`,
    });
    return new NextResponse(upstream.body, { status: 200, headers });
  } catch (err) {
    if (err instanceof ApiError) {
      return NextResponse.json({ detail: err.detail }, { status: err.status || 502 });
    }
    throw err;
  }
}
