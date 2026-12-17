import { NextResponse } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";

export const dynamic = "force-dynamic";

/**
 * Download the live config as a zip (TEMPA-090): what a managed tenant commits to a config repo by hand. The
 * zip streams from tempa-api through this route with the viewer's token added on the server; tempa-api checks
 * `config.read`.
 */
export async function GET() {
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) return NextResponse.json({ detail: "signed out" }, { status: 401 });
  const tenant = session?.tenant ? { tenant: session.tenant } : {};
  try {
    const upstream = await createApiClient({ baseUrl: apiUrl(), token, ...tenant }).exportConfig();
    const headers = new Headers({
      "content-type": "application/zip",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    });
    const disposition = upstream.headers.get("content-disposition");
    headers.set("content-disposition", disposition ?? 'attachment; filename="tempa-config.zip"');
    return new NextResponse(upstream.body, { status: 200, headers });
  } catch (err) {
    if (err instanceof ApiError) {
      return NextResponse.json({ detail: err.detail }, { status: err.status || 502 });
    }
    throw err;
  }
}
