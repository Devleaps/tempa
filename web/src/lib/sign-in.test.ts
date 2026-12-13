import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { landing, loginError } from "./sign-in";

describe("loginError", () => {
  it("names why tempa-api did not record the sign-in", () => {
    expect(loginError(new ApiError("login", 0, "unreachable"))).toBe("api_unreachable");
    expect(loginError(new ApiError("login", 401, "invalid token"))).toBe("api_rejected");
    expect(loginError(new ApiError("login", 500, "boom"))).toBe("api_login_failed");
    expect(loginError(new Error("boom"))).toBe("api_login_failed");
  });

  it("recognises a Microsoft sign-in that belongs to no organisation yet (TEMPA-061)", () => {
    const detail =
      "Your Entra directory c0c0 is not connected to a Tempa tenant on this installation. You are not part of a Tempa organisation yet. Ask your organisation's Tempa admin for an invite, then open the invite link.";
    expect(loginError(new ApiError("login", 403, detail))).toBe("no_organisation");
    expect(loginError(new ApiError("login", 403, "Outside your part of the tree"))).toBe("api_login_failed");
  });

  it("explains a refused /login?tenant= (TEMPA-113)", () => {
    expect(
      loginError(new ApiError("login", 403, "You are not a member of tenant acme. Ask one of its admins.")),
    ).toBe("not_a_member");
    expect(
      loginError(
        new ApiError("login", 403, "This Tempa organisation is suspended. Ask your Tempa administrator."),
      ),
    ).toBe("suspended");
    expect(loginError(new ApiError("login", 400, "X-Tempa-Tenant is not a tenant id"))).toBe("not_a_member");
    // The tenant's login policy (TEMPA-067).
    const notAllowed =
      "This Tempa organisation does not allow signing in with Microsoft. Sign in with Google.";
    expect(loginError(new ApiError("login", 403, notAllowed))).toBe("provider_not_allowed");
    const mfa =
      "This Tempa organisation requires multi-factor authentication. Your Microsoft sign-in did not …";
    expect(loginError(new ApiError("login", 403, mfa))).toBe("mfa_required");
  });

  it("recognises someone not admitted yet (TEMPA-216)", () => {
    const waiting =
      "Your request to join Devleaps is waiting for an admin's approval. Sign in again once it is approved.";
    expect(loginError(new ApiError("login", 403, waiting))).toBe("join_pending");
    const declined = "Your request to join Devleaps was declined. Ask one of its admins for an invite.";
    expect(loginError(new ApiError("login", 403, declined))).toBe("join_denied");
    const invite = "Accept your invite to Devleaps first: open the invite link and choose Accept.";
    expect(loginError(new ApiError("login", 403, invite))).toBe("invite_pending");
  });
});

describe("landing after a sign-in (TEMPA-113)", () => {
  const two = [{ status: "active" }, { status: "active" }];

  it("asks someone without a tenant of their own who belongs to several to choose first", () => {
    expect(landing({ signin_tenant: null }, two, "/audit", null)).toBe("/choose-tenant?next=%2Faudit");
  });

  it("goes straight on otherwise", () => {
    expect(landing({ signin_tenant: "devleaps" }, two, "/audit", null)).toBe("/audit");
    expect(landing({ signin_tenant: null }, two, "/audit", "acme")).toBe("/audit"); // asked for one
    expect(landing({ signin_tenant: null }, [{ status: "active" }], "/", null)).toBe("/");
    expect(landing({ signin_tenant: null }, [{ status: "active" }, { status: "suspended" }], "/", null)).toBe(
      "/",
    );
    expect(landing({ signin_tenant: null }, null, "/", null)).toBe("/");
  });
});
