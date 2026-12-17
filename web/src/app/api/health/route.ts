import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

/** Readiness for the cluster: the server is up. Deliberately does not call tempa-api. */
export function GET() {
  return NextResponse.json({ status: "ok" }, { headers: { "cache-control": "no-store" } });
}
