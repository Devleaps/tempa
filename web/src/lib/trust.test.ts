import { existsSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { CONTENT_CLI_SUMMARY } from "./collected";
import { CLIENT_SIDE_NOTE, SECURITY_MEASURES, TRUST_PAGES } from "./trust";

const APP = new URL("../app/", import.meta.url);

/** Every string the core's trust pages show from `trust.ts`. */
const ALL = [...SECURITY_MEASURES.flatMap((m) => [m.title, m.body]), CLIENT_SIDE_NOTE];

describe("the trust pages (TEMPA-107)", () => {
  it("links from the footer only the trust pages the core serves itself", () => {
    // A module's trust pages (the sub-processors and legal pages of a hosted service) come through its slot.
    expect(TRUST_PAGES.map((p) => p.href)).toEqual(["/security", "/privacy/collected"]);
    for (const { href } of TRUST_PAGES)
      expect(existsSync(new URL(`.${href}/page.tsx`, APP)), href).toBe(true);
  });

  it("carries no placeholder and no unconfirmed fact", () => {
    for (const text of ALL) {
      expect(text).not.toMatch(/\[(CONFIRM|DECIDE)\]|\[[A-Z ]+\]|TODO/);
      expect(text).not.toMatch(/fr-par|nl-ams|SCC|Data Privacy Framework/);
    }
  });

  it("holds for any installation: no hosting provider, region or operator named", () => {
    // A hosted service's own facts (its provider, its sub-processors) are its module's trust pages.
    for (const text of ALL)
      expect(text).not.toMatch(/Scaleway|Devleaps|Azure|AWS|Google Cloud|\bEU regions?\b/);
    const stays = SECURITY_MEASURES.find((m) => m.title === "Your data stays in the installation");
    expect(stays?.body).toMatch(/status report/);
  });

  it("says an admin revokes a device through the API or MCP, not in the app, until TEMPA-247", () => {
    for (const text of ALL) {
      expect(text).not.toMatch(/revoked by an admin/i);
      if (/admin/i.test(text) && /revoke/i.test(text)) expect(text).toMatch(/API or the MCP server/);
    }
  });

  it("names only the sign-in methods production offers, and TLS where it applies", () => {
    const signIn = SECURITY_MEASURES.find((m) => m.title === "Sign-in and sessions")!;
    expect(signIn.body).not.toMatch(/Google|GitHub/);
    expect(ALL.join(" ")).not.toMatch(/All traffic uses TLS/);
  });

  it("says prompt capture is per repo since the CLI with #631, older CLIs should update, and no team-level absolute", () => {
    const telemetry = SECURITY_MEASURES.find((m) => m.title === "Telemetry with pseudonyms")!;
    expect(telemetry.body).toContain(CONTENT_CLI_SUMMARY);
    expect(telemetry.body).toMatch(/decided per repository/);
    expect(telemetry.body).toMatch(/or earlier should update/);
    expect(telemetry.body).not.toMatch(/known issue|currently applies to the developer's whole machine/i);
    expect(ALL.join(" ")).not.toMatch(/never go below team level|never per person/);
  });

  it("never claims compliance or a certificate", () => {
    for (const text of ALL) expect(text).not.toMatch(/compliant|compliance|certified|ISO 27001|SOC 2/i);
  });

  it("names client-side enforcement for what it is", () => {
    expect(CLIENT_SIDE_NOTE).toContain("good faith");
  });
});
