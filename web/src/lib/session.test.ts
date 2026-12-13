import { describe, expect, it } from "vitest";
import { sessionSecret, signValue, verifyValue } from "./cookie-signing";
import {
  accessTokenExpired,
  decodeSession,
  decodeToken,
  encodeSession,
  encodeToken,
  SESSION_MAX_AGE_SECONDS,
  sanitizeNext,
  sessionEnd,
  sessionEnded,
  sessionMaxAge,
  type Session,
} from "./session";

const SECRET = "x".repeat(40);
const session: Session = {
  sub: "oid-1",
  name: "Ada",
  email: "ada@example.com",
  accessExpiresAt: 1_000,
  via: "entra",
};

describe("cookie signing", () => {
  it("round-trips a signed value", () => {
    expect(verifyValue(signValue("payload", SECRET), SECRET)).toBe("payload");
  });

  it("rejects a tampered payload, a tampered MAC, another key and junk", () => {
    const signed = signValue("payload", SECRET);
    const [payload, mac] = [
      signed.slice(0, signed.lastIndexOf(".")),
      signed.slice(signed.lastIndexOf(".") + 1),
    ];
    expect(verifyValue(`${payload}x.${mac}`, SECRET)).toBeNull();
    expect(verifyValue(`${payload}.${mac.slice(0, -1)}A`, SECRET)).toBeNull();
    expect(verifyValue(signed, "y".repeat(40))).toBeNull();
    expect(verifyValue("no-dot", SECRET)).toBeNull();
    expect(verifyValue(".mac", SECRET)).toBeNull();
    expect(verifyValue("", SECRET)).toBeNull();
    expect(verifyValue(undefined, SECRET)).toBeNull();
  });

  it("requires a long secret in production and falls back only in development", () => {
    expect(() => sessionSecret({ NODE_ENV: "production" } as NodeJS.ProcessEnv)).toThrow(
      /TEMPA_WEB_SESSION_SECRET/,
    );
    expect(() =>
      sessionSecret({ NODE_ENV: "production", TEMPA_WEB_SESSION_SECRET: "short" } as NodeJS.ProcessEnv),
    ).toThrow();
    expect(
      sessionSecret({ NODE_ENV: "production", TEMPA_WEB_SESSION_SECRET: SECRET } as NodeJS.ProcessEnv),
    ).toBe(SECRET);
    expect(sessionSecret({ NODE_ENV: "development" } as NodeJS.ProcessEnv)).toMatch(/dev/);
  });
});

describe("session cookie", () => {
  it("round-trips the session", () => {
    expect(decodeSession(encodeSession(session, SECRET), SECRET)).toEqual(session);
  });

  it("treats a forged, unsigned cookie as signed out", () => {
    const forged = Buffer.from(JSON.stringify({ ...session, email: "boss@example.com" })).toString(
      "base64url",
    );
    expect(decodeSession(forged, SECRET)).toBeNull();
    expect(decodeSession(`${forged}.AAAA`, SECRET)).toBeNull();
  });

  it("rejects a signed payload that is not a session", () => {
    expect(decodeSession(signValue(Buffer.from("[]").toString("base64url"), SECRET), SECRET)).toBeNull();
    expect(decodeSession(signValue("not-json", SECRET), SECRET)).toBeNull();
    const noExpiry = Buffer.from(JSON.stringify({ sub: "a", email: "a@b" })).toString("base64url");
    expect(decodeSession(signValue(noExpiry, SECRET), SECRET)).toBeNull();
  });

  it("only knows the entra and dev sign-ins", () => {
    const odd = Buffer.from(JSON.stringify({ ...session, via: "admin" })).toString("base64url");
    expect(decodeSession(signValue(odd, SECRET), SECRET)?.via).toBe("entra");
  });

  it("signs tokens too", () => {
    expect(decodeToken(encodeToken("eyJ.a.b", SECRET), SECRET)).toBe("eyJ.a.b");
    expect(decodeToken("eyJ.a.b", SECRET)).toBeNull();
  });

  it("knows when the access token is due", () => {
    expect(accessTokenExpired(session, 999)).toBe(false);
    expect(accessTokenExpired(session, 1_000)).toBe(true);
  });
});

describe("the end of a sign-in (TEMPA-067)", () => {
  const ending: Session = { ...session, endsAt: 10_000_000 };

  it("round-trips the end and drops a bad one", () => {
    expect(decodeSession(encodeSession(ending, SECRET), SECRET)).toEqual(ending);
    const bad = Buffer.from(JSON.stringify({ ...session, endsAt: "soon" })).toString("base64url");
    expect(decodeSession(signValue(bad, SECRET), SECRET)).toEqual(session);
  });

  it("ends the session and its cookies then, however often the tokens were renewed", () => {
    expect(sessionEnded(ending, 9_999_999)).toBe(false);
    expect(sessionEnded(ending, 10_000_000)).toBe(true);
    expect(sessionMaxAge(ending, 10_000_000 - 3_600_000)).toBe(3600);
    expect(sessionMaxAge(ending, 20_000_000)).toBe(0);
  });

  it("keeps the rolling default for a session from before", () => {
    expect(sessionEnded(session, Number.MAX_SAFE_INTEGER)).toBe(false);
    expect(sessionMaxAge(session)).toBe(SESSION_MAX_AGE_SECONDS);
  });

  it("follows the tenant's session hours, else 12", () => {
    expect(sessionEnd(2, 1_000)).toBe(1_000 + 2 * 3_600_000);
    expect(sessionEnd(undefined, 1_000)).toBe(1_000 + 12 * 3_600_000);
  });
});

describe("sanitizeNext", () => {
  it.each([
    [undefined, "/"],
    ["", "/"],
    ["/audit?actor=a", "/audit?actor=a"],
    ["https://evil.example", "/"],
    ["//evil.example", "/"],
    ["/\\evil.example", "/"],
    ["/login", "/"],
    ["/api/auth/callback", "/"],
    ["/people#invites", "/people#invites"],
    ["/nodes/a%2Fb?x=1", "/nodes/a%2Fb?x=1"],
  ])("%s → %s", (input, expected) => {
    expect(sanitizeNext(input)).toBe(expected);
  });

  // TEMPA-217: the URL parser drops tab, LF and CR anywhere and reads `\` as `/`, so `/\t/evil.example` became
  // `//evil.example` (another host) once a sink resolved it against the origin.
  it.each([
    "/\t/evil.example",
    "/\n/evil.example",
    "/\r\n/evil.example",
    "/\r/evil.example",
    "\t//evil.example",
    "/\u0000/evil.example",
    "/\u007f/evil.example",
    "/\\evil.example",
    "/\t\\evil.example",
    "\\\\evil.example",
    "\\/evil.example",
    "/a\\..\\..\\/evil.example",
    "///evil.example",
    "/.//evil.example",
    "/..//evil.example",
    "/a/..//evil.example",
    "/%2e//evil.example",
    "/%2e%2e//evil.example",
    "https://evil.example/",
    "https:/evil.example",
    "javascript:alert(1)",
    "/\t/login",
  ])("refuses %j", (input) => {
    const out = sanitizeNext(input);
    expect(out).toBe("/");
    expect(new URL(out, "https://tempa.test").origin).toBe("https://tempa.test");
  });

  it("refuses the encoded variants once the query or form is decoded", () => {
    for (const raw of [
      "%2F%09%2Fevil.example",
      "%2F%0A%2Fevil.example",
      "%2F%0D%0A%2Fevil.example",
      "%2F%5Cevil.example",
    ]) {
      const decoded = new URLSearchParams(`next=${raw}`).get("next");
      expect(sanitizeNext(decoded)).toBe("/");
    }
  });

  it("keeps an encoded slash as part of the path, on this origin", () => {
    const out = sanitizeNext("/%2F%2Fevil.example");
    expect(new URL(out, "https://tempa.test").origin).toBe("https://tempa.test");
  });
});
