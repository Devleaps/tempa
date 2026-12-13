import { describe, expect, it } from "vitest";
import { DEFAULT_EXPIRY_DAYS, securityTxt, securityTxtSettings } from "./security-txt";

const NOW = new Date("2026-11-01T10:00:00.000Z");
const env = (over: Record<string, string>) => over as NodeJS.ProcessEnv;

describe("security.txt (RFC 9116)", () => {
  it("does not exist until a contact is configured: no address is ever invented", () => {
    expect(securityTxtSettings(env({}), NOW)).toBeNull();
    expect(securityTxtSettings(env({ TEMPA_WEB_SECURITY_CONTACT: " , " }), NOW)).toBeNull();
  });

  it("refuses the whole setting when one contact is not a mailto:, https: or tel: URI", () => {
    for (const bad of ["security@example.com", "http://example.com/report", "javascript:alert(1)"]) {
      const settings = securityTxtSettings(
        env({ TEMPA_WEB_SECURITY_CONTACT: `mailto:security@example.com,${bad}` }),
        NOW,
      );
      expect(settings, bad).toBeNull();
    }
  });

  it("writes the required and recommended fields", () => {
    const settings = securityTxtSettings(
      env({
        TEMPA_WEB_SECURITY_CONTACT: "mailto:security@example.com, https://example.com/report",
        TEMPA_WEB_SECURITY_EXPIRES: "2027-06-30T00:00:00Z",
        TEMPA_WEB_SECURITY_POLICY_URL: "https://example.com/security-policy",
        TEMPA_WEB_URL: "https://tempa.example.com/",
      }),
      NOW,
    );
    expect(settings).not.toBeNull();
    expect(securityTxt(settings!)).toBe(
      [
        "# Reporting a vulnerability in Tempa (Devleaps). See the policy for scope and safe harbour.",
        "Contact: mailto:security@example.com",
        "Contact: https://example.com/report",
        "Expires: 2027-06-30T00:00:00Z",
        "Preferred-Languages: en, nl",
        "Canonical: https://tempa.example.com/.well-known/security.txt",
        "Policy: https://example.com/security-policy",
        "",
      ].join("\n"),
    );
  });

  it("expires less than a year ahead when no date is configured", () => {
    const settings = securityTxtSettings(env({ TEMPA_WEB_SECURITY_CONTACT: "tel:+31201234567" }), NOW);
    const days = (settings!.expires.getTime() - NOW.getTime()) / 86_400_000;
    expect(days).toBe(DEFAULT_EXPIRY_DAYS);
    expect(days).toBeLessThan(365);
    const text = securityTxt(settings!);
    expect(text).not.toContain("Canonical:");
    expect(text).not.toContain("Policy:");
  });

  it("ignores a policy or canonical origin that is not https", () => {
    const settings = securityTxtSettings(
      env({
        TEMPA_WEB_SECURITY_CONTACT: "mailto:security@example.com",
        TEMPA_WEB_SECURITY_POLICY_URL: "http://example.com/policy",
        TEMPA_WEB_URL: "http://127.0.0.1:3100",
      }),
      NOW,
    );
    expect(settings?.policy).toBeNull();
    expect(settings?.canonical).toBeNull();
  });
});
