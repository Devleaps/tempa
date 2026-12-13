import { NextResponse, type NextRequest } from "next/server";
import { ApiError, createApiClient } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { apiUrl } from "@/lib/env";
import { exportResponseHeaders } from "@/lib/operator-export";
import { sameOriginPost } from "@/lib/origin";

export const dynamic = "force-dynamic";

/**
 * Download a tenant's export (TEMPA-057): a form post from the operator console, same origin only. The file
 * streams from tempa-api through this route with the operator's token added on the server; tempa-api checks
 * that the caller is an operator and records the export in both tenants' audit logs.
 */
export async function POST(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!sameOriginPost(request)) {
    return NextResponse.json({ detail: "cross-site request refused" }, { status: 403 });
  }
  const [token, session] = await Promise.all([getAccessToken(), getSession()]);
  if (!token) return NextResponse.json({ detail: "signed out" }, { status: 401 });
  // The session's tenant as everywhere (TEMPA-066): an operator works in the home tenant.
  const tenant = session?.tenant ? { tenant: session.tenant } : {};
  try {
    const upstream = await createApiClient({ baseUrl: apiUrl(), token, ...tenant }).exportTenant(id);
    return new NextResponse(upstream.body, { status: 200, headers: exportResponseHeaders(upstream, id) });
  } catch (err) {
    if (err instanceof ApiError) {
      return NextResponse.json({ detail: err.detail }, { status: err.status || 502 });
    }
    throw err;
  }
}
