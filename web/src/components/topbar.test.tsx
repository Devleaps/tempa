import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { Me } from "@/lib/api-types";
import { navFor } from "@/lib/nav";
import type { Session } from "@/lib/session";
import { Sidebar } from "./sidebar";
import { Topbar, signedInAs } from "./topbar";

vi.mock("next/navigation", () => ({ usePathname: () => "/get-started" }));

const EMAIL = "zz-test-topbar@example.com";

const SESSION: Session = {
  sub: "zz-test-topbar",
  name: EMAIL,
  email: EMAIL,
  accessExpiresAt: 0,
  via: "tempa",
};

const ME: Me = {
  user_id: "zz-test-topbar",
  email: EMAIL,
  name: null,
  tenant: "coa",
  signin_tenant: "coa",
  default_node: null,
  roles: [{ role: "developer", path: "coa", node: "coa" }],
};

describe("the header's name and e-mail address", () => {
  it("shows the address once for an e-mail sign-in, which has no name", () => {
    expect(signedInAs(SESSION, ME)).toEqual({ name: EMAIL, email: null });
    const html = renderToStaticMarkup(<Topbar session={SESSION} me={ME} />);
    expect(html.split(EMAIL)).toHaveLength(2);
  });

  it("shows the name and the address when there is a name", () => {
    expect(signedInAs({ ...SESSION, name: "Ada Example" }, { ...ME, name: "Ada Example" })).toEqual({
      name: "Ada Example",
      email: EMAIL,
    });
    expect(signedInAs({ ...SESSION, name: "Ada Example" }, null)).toEqual({
      name: "Ada Example",
      email: EMAIL,
    });
  });

  it("compares the two without minding case", () => {
    expect(signedInAs({ ...SESSION, name: EMAIL.toUpperCase() }, null).email).toBeNull();
  });
});

describe("the account menu (#620)", () => {
  const html = renderToStaticMarkup(<Topbar session={{ ...SESSION, name: "Ada Example" }} me={null} />);

  it("opens from the viewer's name, as a native disclosure that works by keyboard", () => {
    expect(html).toMatch(/<details[^>]*>\s*<summary[^>]*>.*Ada Example.*Account.*<\/summary>/s);
  });

  it("names Your logins, Connected apps and Sign out in words, not only an icon", () => {
    expect(html).toMatch(/<a[^>]*href="\/settings\/logins"[^>]*>.*Your logins<\/a>/s);
    expect(html).toMatch(/<a[^>]*href="\/me\/connections"[^>]*>.*Connected apps<\/a>/s);
    expect(html).toMatch(
      /<form[^>]*action="\/api\/auth\/logout" method="post"[^>]*>\s*<button[^>]*>.*Sign out<\/button>/s,
    );
  });

  it("has no icon-only link or button in the header", () => {
    const controls = [...html.matchAll(/<(a|button)\b[^>]*>(.*?)<\/\1>/gs)].map((m) => m[2]!);
    expect(controls.length).toBeGreaterThanOrEqual(3);
    for (const inner of controls) {
      const text = inner
        .replace(/<svg.*?<\/svg>/gs, "")
        .replace(/<[^>]+>/g, "")
        .trim();
      expect(text, inner).not.toBe("");
    }
  });
});

describe("a developer's side menu", () => {
  it("has the Me group with Get started and their work, and the theme picker at its foot", () => {
    const html = renderToStaticMarkup(<Sidebar items={navFor(ME.roles)} theme="temper" />);
    expect(html).toContain('href="/get-started"');
    expect(html).toContain('href="/insights/work"');
    expect(html.indexOf("My devices")).toBeLessThan(html.indexOf("My work"));
    expect(html.indexOf("My work")).toBeLessThan(html.indexOf("Get started"));
    expect(html).toMatch(/aria-current="page"[^>]*>.*Get started/);
    expect(html).not.toContain('href="/people"');
    expect(html).toContain('aria-haspopup="listbox"');
  });
});
