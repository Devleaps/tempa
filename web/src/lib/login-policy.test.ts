import { describe, expect, it } from "vitest";
import { DEFAULT_POLICY, cannotProveMfa, fromForm, policySummary, toForm } from "./login-policy";

describe("login policy form (TEMPA-067)", () => {
  it("round-trips the defaults, every login as null", () => {
    const form = toForm(DEFAULT_POLICY);
    expect(Object.values(form.providers).every(Boolean)).toBe(true);
    expect(form.deviceDays).toBe("");
    expect(fromForm(form)).toEqual({ policy: DEFAULT_POLICY });
  });

  it("sends the ticked logins in one order", () => {
    const form = toForm({ ...DEFAULT_POLICY, allowed_providers: ["email", "entra"] });
    expect(form.providers).toEqual({ entra: true, google: false, github: false, oidc: false, email: true });
    expect(fromForm({ ...form, deviceDays: "30", requireMfa: true })).toEqual({
      policy: {
        allowed_providers: ["entra", "email"],
        session_hours: 12,
        device_days: 30,
        require_mfa: true,
      },
    });
  });

  it.each([
    [{ sessionHours: "0" }, "Session length"],
    [{ sessionHours: "25" }, "Session length"],
    [{ sessionHours: "1.5" }, "Session length"],
    [{ deviceDays: "91" }, "Device login"],
    [{ deviceDays: "x" }, "Device login"],
  ])("refuses %o", (change, message) => {
    const result = fromForm({ ...toForm(DEFAULT_POLICY), ...change });
    expect("error" in result && result.error).toContain(message);
  });

  it("needs at least one login", () => {
    const none = { entra: false, google: false, github: false, oidc: false, email: false };
    expect(fromForm({ ...toForm(DEFAULT_POLICY), providers: none })).toEqual({
      error: "Allow at least one login.",
    });
  });

  it("names the allowed logins that cannot prove MFA", () => {
    const form = toForm(DEFAULT_POLICY);
    expect(cannotProveMfa(form)).toEqual([]);
    expect(cannotProveMfa({ ...form, requireMfa: true })).toEqual(["github", "email"]);
  });

  it("summarises a policy in one line", () => {
    expect(policySummary(DEFAULT_POLICY)).toBe(
      "every login; sign in again every 12 h, devices stay logged in while used; MFA not required.",
    );
    expect(
      policySummary({ allowed_providers: ["entra"], session_hours: 8, device_days: 30, require_mfa: true }),
    ).toBe("Microsoft; sign in again every 8 h, devices every 30 days; MFA required.");
  });
});
