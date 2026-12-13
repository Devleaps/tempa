import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { auditEntriesQuery } from "@/lib/audit";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";

export const dynamic = "force-dynamic";

const PASSED_ON = ["content-type", "content-disposition", "x-tempa-rows"];

/**
 * Download the audit entries the page's filters show, in the viewer's audit scope, as CSV or JSON. Streams
 * from tempa-api with the viewer's token added on the server; tempa-api checks `audit.read` and the scope,
 * and records the export in the audit log.
 */
export async function GET(request: NextRequest) {
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) return NextResponse.json({ detail: "signed out" }, { status: 401 });
  const tenant = session?.tenant ? { tenant: session.tenant } : {};
  try {
    const upstream = await createApiClient({ baseUrl: apiUrl(), token, ...tenant }).exportAuditEntries(
      auditEntriesQuery(request.nextUrl.searchParams),
    );
    const headers = new Headers({ "cache-control": "no-store", "x-content-type-options": "nosniff" });
    for (const name of PASSED_ON) {
      const value = upstream.headers.get(name);
      if (value) headers.set(name, value);
    }
    return new NextResponse(upstream.body, { status: 200, headers });
  } catch (err) {
    if (err instanceof ApiError) {
      return NextResponse.json({ detail: err.detail }, { status: err.status || 502 });
    }
    throw err;
  }
}
