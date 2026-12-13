/**
 * The pages that moved when the navigation was grouped (gap audit 5.4, #620): every old URL lands on its new
 * page with the query kept, permanently, and no new URL redirects again. Runs Next's own matching on
 * next.config.ts.
 */
import { existsSync, readdirSync } from "node:fs";
import path from "node:path";
import { getRedirectUrl, unstable_getResponseFromNextConfig } from "next/experimental/testing/server";
import { describe, expect, it } from "vitest";
import type { Role, RoleBinding } from "@/lib/api-types";
import { EVIDENCE_HREF, landingFor } from "@/lib/nav";
import nextConfig from "../next.config";

const ORIGIN = "https://tempa.example.com";

async function open(url: string): Promise<{ status: number; location: string | null }> {
  const response = await unstable_getResponseFromNextConfig({ url: `${ORIGIN}${url}`, nextConfig });
  const location = getRedirectUrl(response);
  return { status: response.status, location: location && location.replace(ORIGIN, "") };
}

/** Old URL, new URL: the audit's redirect table, with the queries the old links carry. */
const MOVES: [string, string][] = [
  ["/tree", "/teams"],
  ["/tree?q=platform", "/teams?q=platform"],
  ["/nodes/team-platform", "/teams/team-platform"],
  ["/nodes/team-platform?repo=acme%2Fapi", "/teams/team-platform?repo=acme%2Fapi"],
  ["/fleet", "/devices"],
  ["/fleet?filter=stale", "/devices?filter=stale"],
  ["/fleet?node=team-a&filter=behind", "/devices?node=team-a&filter=behind"],
  ["/dashboard", "/insights"],
  ["/dashboard?from=2026-11-01&to=2026-11-07", "/insights?from=2026-11-01&to=2026-11-07"],
  ["/work", "/insights/work"],
  ["/work?node=team-a&view=kanban", "/insights/work?node=team-a&view=kanban"],
  ["/work/item?key=TEMPA-037", "/insights/work/item?key=TEMPA-037"],
  ["/work/delivered.csv?from=2026-11-01", "/insights/work/delivered.csv?from=2026-11-01"],
  ["/audit/evidence", "/evidence"],
  ["/audit/evidence?from=2026-10-01&to=2026-10-31", "/evidence?from=2026-10-01&to=2026-10-31"],
  ["/audit/privacy", "/evidence/privacy"],
  ["/audit", "/evidence/audit"],
  ["/audit?action=device.revoke&before=9", "/evidence/audit?action=device.revoke&before=9"],
  ["/exceptions", "/guardrails/exceptions"],
  ["/exceptions?status=open", "/guardrails/exceptions?status=open"],
  ["/library", "/catalogue/library"],
];

describe("the moved pages", () => {
  it.each(MOVES)("sends %s to %s, permanently", async (from, to) => {
    expect(await open(from)).toEqual({ status: 308, location: to });
  });

  it.each(MOVES)("does not redirect the new page of %s again (no loop)", async (_, to) => {
    expect((await open(to)).location).toBeNull();
  });

  it("keeps the config URLs, the API routes and pages that only start like an old one", async () => {
    for (const url of [
      "/config",
      "/config/drafts/d-1",
      "/api/audit/entries?format=csv",
      "/api/evidence/dpia-starter",
      "/auditx",
      "/treehouse",
      "/me/servers",
      "/settings/logins",
    ]) {
      expect((await open(url)).location, url).toBeNull();
    }
  });

  it("lands every role on a page that is not redirected again (TEMPA-289)", async () => {
    const bind = (role: Role): RoleBinding => ({ role, path: "devleaps", node: "devleaps" });
    const targets = [
      landingFor({ roles: [bind("auditor")] }),
      landingFor({ roles: [bind("developer")] }),
      landingFor({ roles: [], operator: true }),
    ];
    expect(targets).toEqual(["/evidence", "/me", "/operator"]);
    for (const target of targets) expect((await open(target)).location, target).toBeNull();
  });

  it("points every redirect at a page that exists", async () => {
    const app = path.join(import.meta.dirname, "..", "src", "app", "(app)");
    const pages = new Set<string>();
    const walk = (dir: string, route: string): void => {
      for (const entry of readdirSync(dir, { withFileTypes: true })) {
        // A route group, such as the modules' pages in (modules), is no part of the URL.
        const segment = /^\(.+\)$/.test(entry.name) ? "" : `/${entry.name}`;
        if (entry.isDirectory()) walk(path.join(dir, entry.name), `${route}${segment}`);
        else if (entry.name === "page.tsx" || entry.name === "route.ts") pages.add(route || "/");
      }
    };
    walk(app, "");
    // The evidence report is the evidence module's page (TEMPA-324): a build without it (the Community console,
    // or TEMPA_MODULES leaving it out) has no such page.
    const evidenceModule = existsSync(path.join(app, "(modules)", "evidence"));
    for (const rule of await nextConfig.redirects!()) {
      const destination = rule.destination.replace(":id", "[id]").replace("/:path*", "");
      if (destination === EVIDENCE_HREF && !evidenceModule) continue;
      expect(pages.has(destination), rule.destination).toBe(true);
    }
  });
});
