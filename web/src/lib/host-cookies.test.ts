import { NextRequest, NextResponse } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GET as inviteLink } from "@/app/invite/[token]/route";
import { INVITE_COOKIE, encodeInviteCookie, inviteFromCookie } from "./invite";
import {
  adoptLegacyCookies,
  cookieName,
  cookieOptions,
  decodeFlowValue,
  encodeFlowValue,
  expireCookie,
} from "./session";

/**
 * TEMPA-230: production cookies are `__Host-` (Secure, Path=/, no Domain), so another host under the same site
 * cannot plant or overwrite them; the auth cookies' old names are still read for one release; the OIDC flow and
 * invite cookies are signed, so a planted or edited one counts as absent.
 */

const SECRET = "y".repeat(40);
const TOKEN = `tinv_${"a".repeat(43)}`;

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("cookie names", () => {
  it("are __Host- in production and plain in development", () => {
    expect(cookieName("tempa_session", true)).toBe("__Host-tempa_session");
    expect(cookieName("tempa_session", false)).toBe("tempa_session");
  });

  it("are set Secure, on Path=/ and without a Domain in production", () => {
    vi.stubEnv("NODE_ENV", "production");
    const response = NextResponse.json({});
    response.cookies.set(cookieName("tempa_session", true), "v", cookieOptions(60));
    const header = response.headers.getSetCookie()[0]!;
    expect(header).toMatch(/^__Host-tempa_session=v;/);
    expect(header).toMatch(/; Secure/i);
    expect(header).toMatch(/; Path=\/(;|$)/);
    expect(header).not.toMatch(/Domain=/i);
  });

  it("are removed with Secure and Path=/, which a browser needs to drop a __Host- cookie", () => {
    vi.stubEnv("NODE_ENV", "production");
    const response = NextResponse.json({});
    expireCookie(response.cookies, "__Host-tempa_session");
    const header = response.headers.getSetCookie()[0]!;
    expect(header).toMatch(/^__Host-tempa_session=;/);
    expect(header).toMatch(/; Secure/i);
    expect(header).toMatch(/; Path=\//);
    expect(header).toMatch(/Expires=Thu, 01 Jan 1970/);
  });
});

describe("the old auth cookie names, for one release", () => {
  const pairs = [["__Host-tempa_session", "tempa_session"]] as const;

  function request(cookie: string): NextRequest {
    return new NextRequest("https://tempa.test/", { headers: { cookie } });
  }

  it("are taken over under the new name when it is absent", () => {
    const req = request("tempa_session=old");
    expect(adoptLegacyCookies(req.cookies, pairs)).toEqual(["__Host-tempa_session"]);
    expect(req.cookies.get("__Host-tempa_session")?.value).toBe("old");
  });

  it("are the three auth cookies in a production build, and signing out clears both names", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.resetModules();
    const prod = await import("./session");
    expect(prod.SESSION_COOKIE).toBe("__Host-tempa_session");
    expect(prod.OIDC_STATE_COOKIE).toBe("__Host-tempa_oidc_state");
    expect(prod.LEGACY_AUTH_COOKIES).toEqual([
      ["__Host-tempa_session", "tempa_session"],
      ["__Host-tempa_access_token", "tempa_access_token"],
      ["__Host-tempa_refresh_token", "tempa_refresh_token"],
    ]);
    expect(prod.AUTH_COOKIES).toEqual(
      expect.arrayContaining(["__Host-tempa_session", "tempa_session", "tempa_refresh_token"]),
    );
    vi.resetModules();
  });

  it("never replace a cookie under the new name", () => {
    const req = request("tempa_session=old; __Host-tempa_session=new");
    expect(adoptLegacyCookies(req.cookies, pairs)).toEqual([]);
    expect(req.cookies.get("__Host-tempa_session")?.value).toBe("new");
  });
});

describe("signed flow and invite cookies", () => {
  it("round-trips a flow value and refuses an unsigned or edited one", () => {
    const value = encodeFlowValue("state-1", SECRET);
    expect(decodeFlowValue(value, SECRET)).toBe("state-1");
    expect(decodeFlowValue("state-1", SECRET)).toBeNull();
    expect(decodeFlowValue(`${value}x`, SECRET)).toBeNull();
    expect(decodeFlowValue(value.replace("state-1", "state-2"), SECRET)).toBeNull();
  });

  it("round-trips an invite token and refuses an unsigned, edited or non-token one", () => {
    expect(inviteFromCookie(encodeInviteCookie(TOKEN, SECRET), SECRET)).toBe(TOKEN);
    expect(inviteFromCookie(TOKEN, SECRET)).toBeNull();
    const forged = encodeInviteCookie(TOKEN, SECRET).replace(TOKEN, `tinv_${"b".repeat(43)}`);
    expect(inviteFromCookie(forged, SECRET)).toBeNull();
    expect(inviteFromCookie(encodeInviteCookie("not-a-token", SECRET), SECRET)).toBeNull();
  });

  it("keeps the invite link's token in a signed cookie", async () => {
    vi.stubEnv("TEMPA_WEB_URL", "https://tempa.test");
    const response = await inviteLink(new NextRequest(`https://tempa.test/invite/${TOKEN}`), {
      params: Promise.resolve({ token: TOKEN }),
    });
    const header = response.headers.getSetCookie().find((c) => c.startsWith(`${INVITE_COOKIE}=`))!;
    const value = decodeURIComponent(header.split(";")[0]!.slice(INVITE_COOKIE.length + 1));
    expect(value).not.toBe(TOKEN);
    expect(inviteFromCookie(value)).toBe(TOKEN);
  });
});
