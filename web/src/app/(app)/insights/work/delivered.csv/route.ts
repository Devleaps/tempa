import type { NextRequest } from "next/server";
import { dayRange } from "@/lib/format";
import { load } from "@/lib/server-api";
import { deliveredCsv, workPolicy } from "@/lib/work";

/** The delivered list of the work board as CSV, for the same node and period as the page. */
export async function GET(request: NextRequest) {
  const sp = request.nextUrl.searchParams;
  const node = sp.get("node") ?? undefined;
  const policy = workPolicy(sp.get("policy") ?? undefined);
  const range = dayRange(sp.get("from") ?? undefined, sp.get("to") ?? undefined);
  const result = await load((api) =>
    api.workDelivered({ ...(node ? { node } : {}), ...(policy ? { policy } : {}), ...range }),
  );
  if ("error" in result) {
    return new Response(`${result.error.detail}\n`, {
      status: result.error.status || 502,
      headers: { "content-type": "text/plain; charset=utf-8" },
    });
  }
  const name = `delivered-${sp.get("from") ?? "start"}-${sp.get("to") ?? "now"}.csv`.replace(/[^\w.-]/g, "");
  return new Response(deliveredCsv(result.data.rows), {
    headers: {
      "content-type": "text/csv; charset=utf-8",
      "content-disposition": `attachment; filename="${name}"`,
      "cache-control": "no-store",
    },
  });
}
