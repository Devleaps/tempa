import { NextResponse } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";

export const dynamic = "force-dynamic";

const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const FILES = {
  json: { type: "application/json; charset=utf-8", extension: "json" },
  text: { type: "text/plain; charset=utf-8", extension: "txt" },
};

/**
 * Download a pull request's timeline, as data (`format=json`, the default) or to read (`format=text`), the
 * viewer's token added on the server. tempa-api checks `decision_trail.read` and the plan, and records the export.
 * Always an attachment with `nosniff`: a transcript can hold markup, and no browser may render it here.
 */
export async function GET(request: Request) {
  const query = new URL(request.url).searchParams;
  const id = query.get("id") ?? "";
  const format = query.get("format") === "text" ? "text" : "json";
  if (!ID.test(id)) return NextResponse.json({ detail: "no such decision trail" }, { status: 404 });
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) return NextResponse.json({ detail: "signed out" }, { status: 401 });
  const tenant = session?.tenant ? { tenant: session.tenant } : {};
  try {
    const client = createApiClient({ baseUrl: apiUrl(), token, ...tenant });
    const upstream = await client.trailTimelineExport(id, format);
    const { type, extension } = FILES[format];
    const headers = new Headers({
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      "content-type": type,
      "content-disposition": `attachment; filename="timeline-${id}.${extension}"`,
    });
    return new NextResponse(upstream.body, { status: 200, headers });
  } catch (err) {
    if (err instanceof ApiError) {
      return NextResponse.json({ detail: err.detail }, { status: err.status || 502 });
    }
    throw err;
  }
}
