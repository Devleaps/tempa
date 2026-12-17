import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import type { Member } from "./api-types";
import {
  INVITE_ERRORS,
  encodeInviteCookie,
  inviteDecision,
  inviteError,
  inviteForSignIn,
  isInviteToken,
} from "./invite";
import { isEmail, isRevocable, personLabel, revocableRoles, roleLabel } from "./people";

const ann: Member = {
  user_id: "u1",
  email: "ann@example.com",
  name: "Ann",
  roles: [
    { role: "team_lead", source: "config" },
    { role: "developer", source: "manual" },
    { role: "platform_owner", source: "manual" },
  ],
};

describe("people helpers", () => {
  it("offers to revoke only manual roles the viewer may hand out", () => {
    expect(revocableRoles(ann, ["developer", "team_lead", "node_admin"])).toEqual(["developer"]);
    expect(revocableRoles(ann, [])).toEqual([]);
  });

  it("offers to revoke a role the tenant's partner gave, like a manual one (TEMPA-168)", () => {
    const consultant: Member = {
      user_id: "u2",
      email: "con@example.com",
      name: null,
      roles: [
        { role: "developer", source: "partner" },
        { role: "auditor", source: "config" },
      ],
    };
    expect(revocableRoles(consultant, ["developer", "auditor"])).toEqual(["developer"]);
    expect(isRevocable({ role: "developer", source: "partner" }, [])).toBe(false);
  });

  it("labels people and roles", () => {
    expect(personLabel(ann)).toBe("Ann (ann@example.com)");
    expect(personLabel({ name: null, email: "x@y.z" })).toBe("x@y.z");
    expect(roleLabel("node_admin")).toBe("Node admin");
    expect(roleLabel("custom")).toBe("custom");
  });

  it("checks e-mail addresses loosely, like the API", () => {
    expect(isEmail(" new@example.com ")).toBe(true);
    expect(isEmail("new@example")).toBe(false);
    expect(isEmail("not an email")).toBe(false);
  });
});

describe("the invite link", () => {
  it("only keeps something that looks like a token", () => {
    expect(isInviteToken(`tinv_${"a".repeat(43)}`)).toBe(true);
    expect(isInviteToken("tinv_short")).toBe(false);
    expect(isInviteToken(`trt_${"a".repeat(43)}`)).toBe(false);
    expect(isInviteToken(`tinv_${"a".repeat(40)}/../x`)).toBe(false);
    expect(isInviteToken(undefined)).toBe(false);
  });

  it("explains a failed accept and drops a spent token", () => {
    const fail = (status: number, detail: string) =>
      inviteError(new ApiError("acceptInvite", status, detail));
    expect(fail(404, "not valid here")).toEqual({ error: "not_found", spent: true });
    expect(fail(410, "This invite expired on 2026-11-08.")).toEqual({ error: "expired", spent: true });
    expect(fail(410, "This invite was withdrawn.")).toEqual({ error: "withdrawn", spent: true });
    expect(fail(410, "This invite was already used.")).toEqual({ error: "used", spent: true });
    expect(fail(503, "down")).toEqual({ error: "failed", spent: false });
    expect(inviteError(new Error("x"))).toEqual({ error: "failed", spent: false });
    expect(Object.keys(INVITE_ERRORS)).toContain("cross_site");
    // Another address (TEMPA-222): confirm a developer invite; a higher role needs the invited address.
    expect(fail(409, "Confirm that you want to accept it")).toEqual({ error: "confirm", spent: false });
    expect(fail(403, "so only that address can accept it")).toEqual({ error: "address", spent: false });
  });

  it("decides what the invite page offers for the signed-in address (TEMPA-222)", () => {
    const invite = (role: string) => ({ email: "ann@example.com", role });
    expect(inviteDecision(invite("node_admin"), "ANN@example.com")).toBe("match");
    expect(inviteDecision(invite("developer"), "bob@example.com")).toBe("confirm");
    expect(inviteDecision(invite("team_lead"), "bob@example.com")).toBe("refused");
    expect(inviteDecision(invite("developer"), null)).toBe("confirm");
  });

  it("sends the invite only with a sign-in that came for it (TEMPA-222)", () => {
    const secret = "s".repeat(32);
    const cookie = encodeInviteCookie(`tinv_${"a".repeat(43)}`, secret);
    expect(inviteForSignIn(cookie, "/invite", secret)).toBe(`tinv_${"a".repeat(43)}`);
    expect(inviteForSignIn(cookie, "/invite?x=1", secret)).toBe(`tinv_${"a".repeat(43)}`);
    expect(inviteForSignIn(cookie, "/", secret)).toBeNull();
    expect(inviteForSignIn(cookie, "/invitees", secret)).toBeNull();
    expect(inviteForSignIn(`tinv_${"a".repeat(43)}`, "/invite", secret)).toBeNull(); // unsigned
  });
});
