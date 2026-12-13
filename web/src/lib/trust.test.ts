import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { CONTENT_CLI_SUMMARY } from "./collected";
import {
  CLIENT_SIDE_NOTE,
  IDENTITY_PROVIDERS,
  LEGAL_DOCUMENTS,
  NOT_SUB_PROCESSORS,
  PLANNED_SUB_PROCESSORS,
  SECURITY_MEASURES,
  SUB_PROCESSORS,
  SUB_PROCESSORS_CHANGED,
  changedLabel,
} from "./trust";

const DOCS = new URL("../../../docs/", import.meta.url);

/** Every string the trust pages show from `trust.ts`. */
const ALL = [
  ...SECURITY_MEASURES.flatMap((m) => [m.title, m.body]),
  CLIENT_SIDE_NOTE,
  ...SUB_PROCESSORS.flatMap((s) => Object.values(s)),
  ...IDENTITY_PROVIDERS.flatMap((i) => Object.values(i)),
  ...PLANNED_SUB_PROCESSORS.flatMap((p) => Object.values(p)),
  ...NOT_SUB_PROCESSORS.flatMap((n) => [n.title, n.body]),
  ...LEGAL_DOCUMENTS.flatMap((d) => [d.title, d.what]),
];

describe("the trust pages (TEMPA-107)", () => {
  it("publishes none of the unreviewed legal texts", () => {
    expect(LEGAL_DOCUMENTS.map((d) => d.title)).toEqual([
      "Terms of service",
      "Privacy policy",
      "Data processing agreement",
    ]);
    expect(LEGAL_DOCUMENTS.every((d) => d.status === "on-request" || d.status === "coming-soon")).toBe(true);
    // No sentence of a draft appears on a page: take every long line of the drafts and look for it.
    for (const draft of ["terms-of-service.md", "privacy-policy.md", "dpa.md"]) {
      const lines = readFileSync(new URL(`legal/${draft}`, DOCS), "utf8")
        .split("\n")
        .map((line) => line.trim())
        .filter((line) => line.length > 60 && !line.startsWith("|"));
      for (const line of lines) {
        for (const text of ALL) expect(text.includes(line.slice(0, 60)), `${draft}: ${line}`).toBe(false);
      }
    }
  });

  it("carries no placeholder and no unconfirmed fact", () => {
    for (const text of ALL) {
      expect(text).not.toMatch(/\[(CONFIRM|DECIDE)\]|\[[A-Z ]+\]|TODO/);
      expect(text).not.toMatch(/fr-par|nl-ams|SCC|Data Privacy Framework/);
    }
  });

  it("names the sub-processors in use from the draft list", () => {
    const draft = readFileSync(new URL("legal/sub-processors.md", DOCS), "utf8");
    const inUse = draft.slice(draft.indexOf("## In use"), draft.indexOf("## Identity providers"));
    for (const sub of SUB_PROCESSORS) expect(inUse).toContain(sub.name);
    expect(SUB_PROCESSORS.map((s) => s.location)).toEqual(["EU", "EU and US"]);
  });

  it("lists Microsoft 365 as in use for e-mail and plans only what is not switched on (TEMPA-284)", () => {
    const mail = SUB_PROCESSORS.find((s) => s.name.includes("Microsoft"));
    expect(mail?.service).toMatch(/Microsoft 365/);
    expect(mail?.service).toMatch(/e-mail/i);
    expect(PLANNED_SUB_PROCESSORS.map((p) => p.use).join(" ")).not.toMatch(/e-mail/i);
    // Production sets no Stripe keys yet (argocd devleaps-prd deployment-api.yaml), so Stripe stays planned.
    expect(SUB_PROCESSORS.map((s) => s.name).join(" ")).not.toContain("Stripe");
    expect(PLANNED_SUB_PROCESSORS.map((p) => p.use).join(" ")).toContain("Stripe");
  });

  it("carries the draft list's version and the date it last changed (TEMPA-284)", () => {
    expect(SUB_PROCESSORS_CHANGED.date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    const draft = readFileSync(new URL("legal/sub-processors.md", DOCS), "utf8");
    expect(draft).toContain(
      `Version: draft ${SUB_PROCESSORS_CHANGED.version}, ${SUB_PROCESSORS_CHANGED.date}.`,
    );
    expect(draft).toContain(`| ${SUB_PROCESSORS_CHANGED.date} |`);
    expect(changedLabel({ version: "0.2", date: "2026-11-05" })).toBe(
      "Version 0.2, last changed on 5 November 2026",
    );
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
