/**
 * The core's trust pages (TEMPA-107) as data. The pages about a hosted service, its sub-processors and the status
 * of its legal documents, come from the module that runs the service, through the slot `trustPages`
 * (docs/modules.md). Rules, checked by `trust.test.ts`:
 *  - Security names only measures that are in place and proved by a test (the threat model's *mitigated*
 *    rows, docs/security/threat-model.md); its gaps stay internal.
 *  - No "compliant" or "certified".
 *  - Every claim is true of the code that runs today (TEMPA-284, gap audit section 3).
 */
import { CONTENT_CLI_SUMMARY } from "./collected";
import { LOCK_DOWN_NOTE } from "./product";

export interface Measure {
  title: string;
  body: string;
}

export const SECURITY_MEASURES: Measure[] = [
  {
    title: "Tenants kept apart by the database",
    body: "Every organisation's rows live behind forced row-level security in Postgres. The tenant comes from the signed-in session, not from each query, and a request without one sees no rows at all. Tests prove each of these rules on every change.",
  },
  {
    title: "Secrets encrypted, keys in a vault",
    body: "The credentials you give Tempa (Git tokens, deploy keys, webhook and MCP secrets) are envelope-encrypted in the database; the key that unlocks them, and every installation secret, is kept outside the database, in the installation's secret manager.",
  },
  {
    title: "An audit log that shows tampering",
    body: "Every configuration change, role and sign-in is written to an append-only log: the database refuses changes and deletions, and each organisation's entries form a hash chain.",
  },
  {
    title: "Telemetry with pseudonyms",
    // Per-repo capture since CLI 0.1.7 (#590, #631); the retention caveat stays until #611 (TEMPA-284).
    body: `Usage telemetry is pseudonymised per organisation on arrival. Prompt text and tool details are dropped unless you switch them on for a team. ${CONTENT_CLI_SUMMARY} Telemetry events expire after the retention you set (a change applies to events recorded after it); some records in the main database, such as daily decision counts, are kept longer for now. Dashboards show teams by default. A team's work board shows names only after you record a DPIA or decision for it, and there is no minimum team size, so a team of one is one person.`,
  },
  {
    title: "Sign-in and sessions",
    body: "Microsoft or an e-mail link, as your organisation allows; your login policy can require multi-factor authentication and limit how long a sign-in lasts. Web sessions are signed, http-only cookies. Developers can revoke their own devices in the web app; an admin can revoke any device through the API or the MCP server.",
  },
  {
    title: "Hardened web app",
    body: "Access tokens stay on the server: the web app calls the API for you, so the browser never holds one. Pages cannot be framed, content types are not sniffed and no URL leaks to other sites as a referrer. All traffic over the internet uses TLS.",
  },
  {
    title: "Your data stays in the installation",
    body: "Tempa runs where its operator installs it, with its own database, so the operator decides the region and the provider. It sends nothing to its makers; an operator can switch on a daily status report, which carries only the version, the edition and health checks, never an organisation's data.",
  },
];

/** What client-side enforcement means, said plainly; the lock-down packs per harness come from `HARNESSES`. */
export const CLIENT_SIDE_NOTE = `Tempa's guardrails run in each developer's own coding agent: a control for teams that work in good faith, with an audit trail, not a barrier against someone determined to get around it on their own laptop. ${LOCK_DOWN_NOTE}`;

/**
 * The core's trust pages, for the public footer. The modules' trust pages (the slot `trustPages`) follow them
 * (`trustPages()` in module-slots.ts); every public page, a module's too, is in the sitemap (`SITE_PAGES`).
 */
export const TRUST_PAGES: { href: string; label: string }[] = [
  { href: "/security", label: "Security" },
  { href: "/privacy/collected", label: "What Tempa collects" },
];
