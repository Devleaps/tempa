/** The export download's headers (TEMPA-057): tempa-api's file name when it gives a safe one, else ours. */
export function exportResponseHeaders(
  upstream: Pick<Response, "headers">,
  id: string,
): Record<string, string> {
  const given = upstream.headers.get("content-disposition") ?? "";
  const match = /filename="([A-Za-z0-9._-]+)"/.exec(given);
  const name = match?.[1] ?? `tempa-export-${id.replace(/[^a-z0-9-]/g, "")}.json`;
  return {
    "content-type": "application/json",
    "content-disposition": `attachment; filename="${name}"`,
    "cache-control": "no-store",
  };
}
