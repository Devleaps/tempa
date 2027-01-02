import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { RoleBinding } from "@/lib/api-types";
import { navFor, setupOpen, withExceptionBadge, withSetUp } from "@/lib/nav";
import { NavLinks, Sidebar } from "./sidebar";

vi.mock("next/navigation", () => ({ usePathname: () => "/me/devices" }));

const developer: RoleBinding[] = [{ role: "developer", path: "devleaps.team-data", node: "team-data" }];
const owner: RoleBinding[] = [{ role: "platform_owner", path: "devleaps", node: "devleaps" }];

/** An installation with the evidence module (TEMPA-324): GET /v1/me hands over its report item. */
const EVIDENCE_MODULE = {
  menu: [
    {
      module: "evidence",
      section: "evidence",
      label: "Evidence report",
      href: "/evidence",
      icon: "evidence",
      read_only: false,
    },
  ],
};

/** The links in the order they render, with the group they sit in. */
function links(html: string): string[] {
  return [...html.matchAll(/href="([^"]+)"/g)].map((m) => m[1]!);
}

/** The headings of the groups in the order they render. */
function headings(html: string): string[] {
  return [...html.matchAll(/<p id="[^"]+"[^>]*>([^<]+)<\/p>/g)].map((m) => m[1]!);
}

/** The links under one heading, up to the next. */
function under(html: string, heading: string): string[] {
  const [, rest] = html.split(`>${heading}</p>`);
  return links(rest!.split("</div>")[0]!);
}

describe("the grouped side menu (gap audit 5.4, #620)", () => {
  it("gives a platform owner every group under its heading, Me last", () => {
    const html = renderToStaticMarkup(<NavLinks items={navFor(owner, false, EVIDENCE_MODULE)} current="/" />);
    expect(headings(html)).toEqual([
      "Organisation",
      "What agents get",
      "Insights",
      "Evidence",
      "Admin",
      "Me",
    ]);
    expect(under(html, "Organisation")).toEqual(["/teams", "/people", "/devices"]);
    expect(under(html, "What agents get")).toEqual([
      "/catalogue/library",
      "/guardrails",
      "/context",
      "/config",
    ]);
    expect(under(html, "Insights")).toEqual(["/insights", "/insights/work"]);
    expect(under(html, "Evidence")).toEqual([
      "/evidence/audit",
      "/evidence/decision-trails",
      "/evidence/trail-checks",
      "/evidence/privacy",
      "/evidence",
    ]);
    expect(under(html, "Admin")).toEqual(["/settings"]);
    expect(html).toContain("Teams and repos");
    expect(html).toContain("Standards and skills");
    expect(html).toContain("Adoption and decisions");
    // Every group is a labelled group, each with its own heading id.
    const ids = [...html.matchAll(/aria-labelledby="([^"]+)"/g)].map((m) => m[1]);
    expect(new Set(ids).size).toBe(6);
  });

  it("gives a developer the overview and a Me group with their own pages", () => {
    const html = renderToStaticMarkup(<NavLinks items={navFor(developer)} current="/me/devices" />);
    expect(links(html)).toEqual([
      "/",
      "/me",
      "/me/devices",
      "/me/decisions",
      "/me/notifications",
      "/insights/work",
      "/get-started",
      "/me/connections",
      "/me/servers",
    ]);
    expect(headings(html)).toEqual(["Me"]);
    expect(html).toMatch(/role="group" aria-labelledby="([^"]+)".*<p id="\1"[^>]*>Me<\/p>/);
    expect(html).toContain("My work");
    expect(html).toMatch(/aria-current="page"[^>]*>.*My devices/);
  });

  it("puts Me after an admin's groups, with their own MCP servers and without a second work board", () => {
    const html = renderToStaticMarkup(<NavLinks items={navFor(owner, false, EVIDENCE_MODULE)} current="/" />);
    expect(under(html, "Me")).toEqual([
      "/me",
      "/me/devices",
      "/me/decisions",
      "/me/notifications",
      "/get-started",
      "/me/connections",
      "/me/servers",
    ]);
    expect(html.match(/href="\/insights\/work"/g)).toHaveLength(1);
    // Context is the tenant's endpoints, MCP servers the viewer's own sign-ins: each shown once.
    expect(html.match(/href="\/me\/servers"/g)).toHaveLength(1);
    expect(html.match(/href="\/context"/g)).toHaveLength(1);
  });

  it("shows the open exception requests as a badge on Guardrails, and none at zero (TEMPA-278)", () => {
    const html = renderToStaticMarkup(<NavLinks items={withExceptionBadge(navFor(owner), 3)} current="/" />);
    expect(html).toMatch(/href="\/guardrails"[^>]*>.*Guardrails<span[^>]*>3<span class="sr-only"> open/);
    const none = renderToStaticMarkup(<NavLinks items={withExceptionBadge(navFor(owner), 0)} current="/" />);
    expect(none).not.toContain(" open</span>");
  });

  it("puts the evidence report, the audit log, the decision trails and Privacy under Evidence, before Me (TEMPA-288)", () => {
    const auditor: RoleBinding[] = [{ role: "auditor", path: "devleaps", node: "devleaps" }];
    const html = renderToStaticMarkup(
      <NavLinks items={navFor(auditor, false, EVIDENCE_MODULE)} current="/evidence" />,
    );
    expect(under(html, "Evidence")).toEqual([
      "/evidence/audit",
      "/evidence/decision-trails",
      "/evidence/trail-checks",
      "/evidence/privacy",
      "/evidence",
    ]);
    expect(html.split(">Evidence</p>")[1]).toMatch(/aria-current="page"[^>]*>.*Evidence report/);
    expect(headings(html).slice(-2)).toEqual(["Evidence", "Me"]);
    expect(renderToStaticMarkup(<NavLinks items={navFor(developer)} current="/" />)).not.toContain(
      ">Evidence</p>",
    );
  });

  it("shows Set up first, above the Overview, only while the checklist is open", () => {
    const open = withSetUp(navFor(owner), setupOpen(owner, { complete: false, dismissed: false }));
    const html = renderToStaticMarkup(<NavLinks items={open} current="/setup" />);
    expect(links(html).slice(0, 2)).toEqual(["/setup", "/"]);
    expect(html).toMatch(/aria-current="page"[^>]*>.*Set up/);
    const done = withSetUp(navFor(owner), setupOpen(owner, { complete: true, dismissed: false }));
    expect(links(renderToStaticMarkup(<NavLinks items={done} current="/" />))).not.toContain("/setup");
  });

  it("has no empty group", () => {
    const html = renderToStaticMarkup(<NavLinks items={navFor(owner).filter((i) => !i.group)} current="/" />);
    expect(html).not.toContain('role="group"');
  });

  it("renders the same links in the column the phone-width drawer opens with", () => {
    // The drawer (below lg) and the column (from lg up) both render NavLinks; the column is in the first paint.
    const html = renderToStaticMarkup(<Sidebar items={navFor(developer)} theme="orange" />);
    expect(html).toContain('aria-label="Open navigation"');
    expect(links(html)).toEqual(
      expect.arrayContaining(["/me/devices", "/insights/work", "/get-started", "/me/connections"]),
    );
    expect(html).toContain(">Me</p>");
  });
});

describe("the tenant under the logo (TEMPA-252)", () => {
  it("names the tenant the viewer works in, not a fixed company", () => {
    const html = renderToStaticMarkup(<Sidebar items={navFor(developer)} theme="orange" tenant="Client A" />);
    expect(html).toContain('aria-label="Tempa home, Client A"');
    expect(html).toMatch(/title="Client A">Client A<\/span>/);
    expect(html).not.toContain("Devleaps Federated Factory");
  });

  it("shows only the logo before the tenant is known", () => {
    const html = renderToStaticMarkup(<Sidebar items={navFor(developer)} theme="orange" />);
    expect(html).toContain('aria-label="Tempa home"');
    expect(html).not.toContain("Devleaps Federated Factory");
  });
});
