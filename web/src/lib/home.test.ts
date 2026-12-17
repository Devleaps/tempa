import { describe, expect, it, vi } from "vitest";
import { HAS_HOME_PAGE, HOME_PATH, homeRewrite, isProbeOfRoot, signedIn } from "./home";
import type { Session } from "./session";

// The core on its own: no module's public pages, whatever the overlay brought into this build.
vi.mock("@/generated/module-pages", () => ({ MODULE_PUBLIC_PAGES: [] }));

const NOW = Date.UTC(2026, 10, 3, 12);

function session(extra: Partial<Session> = {}): Session {
  return {
    sub: "zz-test-home",
    email: "dev@example.com",
    name: "Dev",
    accessExpiresAt: NOW + 60_000,
    via: "entra",
    ...extra,
  } as Session;
}

describe("the public home page at / (TEMPA-101)", () => {
  it("has no home page in the core: / is the console, so a visitor goes through the sign-in", () => {
    expect(HAS_HOME_PAGE).toBe(false);
    expect(homeRewrite("/", false)).toBeNull();
  });

  it("serves a module's home page at / to a visitor without a session", () => {
    expect(homeRewrite("/", false, true)).toBe(HOME_PATH);
  });

  it("keeps the admin overview for a signed-in person, and other paths as they are", () => {
    expect(homeRewrite("/", true, true)).toBeNull();
    expect(homeRewrite("/tree", false, true)).toBeNull();
    expect(homeRewrite("/home", false, true)).toBeNull();
  });

  it("knows a Kubernetes probe of / from a visitor", () => {
    expect(isProbeOfRoot("/", new Headers({ "user-agent": "kube-probe/1.31" }))).toBe(true);
    expect(isProbeOfRoot("/tree", new Headers({ "user-agent": "kube-probe/1.31" }))).toBe(false);
    expect(isProbeOfRoot("/", new Headers({ "user-agent": "Mozilla/5.0" }))).toBe(false);
    expect(isProbeOfRoot("/", new Headers())).toBe(false);
  });

  it("counts a session as signed in only when it can be used", () => {
    expect(signedIn(session(), "token", false, NOW)).toBe(true);
    // An access token that is due is renewed by the gate, so it still counts.
    expect(signedIn(session({ accessExpiresAt: NOW - 1 }), "token", false, NOW)).toBe(true);
    expect(signedIn(null, "token", false, NOW)).toBe(false);
    expect(signedIn(session(), null, false, NOW)).toBe(false);
    expect(signedIn(session({ endsAt: NOW - 1 }), "token", false, NOW)).toBe(false);
    expect(signedIn(session({ via: "dev" }), "token", true, NOW)).toBe(false);
    expect(signedIn(session({ via: "dev" }), "token", false, NOW)).toBe(true);
  });
});
