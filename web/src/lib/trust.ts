/**
 * The trust pages (TEMPA-107) as data. Rules, checked by `trust.test.ts`:
 *  - Security names only measures that are in place and proved by a test (the threat model's *mitigated*
 *    rows, docs/security/threat-model.md); its gaps stay internal.
 *  - Sub-processors carry the facts of docs/legal/sub-processors.md, never its `[CONFIRM]` parts.
 *  - The terms, the privacy policy and the DPA are not published: counsel has not reviewed the drafts
 *    (docs/legal, TEMPA-128). `/legal` says how to get them.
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
    body: "The credentials you give Tempa (Git tokens, deploy keys, webhook and MCP secrets) are envelope-encrypted in the database; the key that unlocks them, and every installation secret, is in Scaleway's secret manager.",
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
    title: "Hosted in the EU",
    body: "Tempa runs on Scaleway, a European cloud provider, in its EU regions, and is run by Devleaps, a Dutch company.",
  },
];

/** What client-side enforcement means, said plainly; the lock-down packs per harness come from `HARNESSES`. */
export const CLIENT_SIDE_NOTE = `Tempa's guardrails run in each developer's own coding agent: a control for teams that work in good faith, with an audit trail, not a barrier against someone determined to get around it on their own laptop. ${LOCK_DOWN_NOTE}`;

export interface SubProcessor {
  name: string;
  service: string;
  data: string;
  location: string;
}

export const SUB_PROCESSORS: SubProcessor[] = [
  {
    name: "Scaleway SAS (France)",
    service:
      "Hosting: Kubernetes, managed PostgreSQL and its backups, secret manager, block storage, networking",
    data: "All customer data: configuration, accounts and roles, devices, audit log, encrypted secrets, pseudonymised telemetry",
    location: "EU",
  },
  {
    // Production sends mail with TEMPA_MAIL_TRANSPORT=graph (TEMPA-196).
    name: "Microsoft Ireland Operations Ltd",
    service:
      "E-mail through Microsoft 365 (Exchange Online): invitations and sign-in links, sent from a Devleaps mailbox",
    data: "The recipient's e-mail address and the invitation or sign-in message",
    location: "EU and US",
  },
];

/** The version and date of docs/legal/sub-processors.md that this list follows; a test keeps them in step. */
export const SUB_PROCESSORS_CHANGED = { version: "0.2", date: "2026-11-15" } as const;

const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

/** "Version 0.2, last changed on 15 November 2026", from the ISO date, the same in every time zone. */
export function changedLabel({ version, date }: { version: string; date: string }): string {
  const [year, month, day] = date.split("-").map(Number);
  return `Version ${version}, last changed on ${day} ${MONTHS[(month ?? 1) - 1]} ${year}`;
}

export interface IdentityProvider {
  name: string;
  when: string;
}

/** They sign people in when the customer or its people choose them, and receive only what sign-in needs. */
export const IDENTITY_PROVIDERS: IdentityProvider[] = [
  { name: "Microsoft (Microsoft Entra ID)", when: "Microsoft sign-in" },
  { name: "Google", when: "when Google sign-in is offered and chosen; not offered yet" },
  { name: "GitHub", when: "when GitHub sign-in is offered and chosen; not offered yet" },
];

export const PLANNED_SUB_PROCESSORS: { use: string; note: string }[] = [
  {
    use: "Payments (Stripe)",
    note: "for billing paid plans; built, but not switched on, so Stripe processes no customer data yet",
  },
];

export const NOT_SUB_PROCESSORS: Measure[] = [
  {
    title: "Your own integrations",
    body: "The Git host Tempa reads your configuration from and the MCP servers you configure: you choose and contract them, and Tempa connects with your credentials.",
  },
  {
    title: "Your coding agents' model providers",
    body: "Tempa calls no model provider. Prompts go from the developer's agent to the provider you chose.",
  },
];

export type LegalStatus = "on-request" | "coming-soon";

export interface LegalDocument {
  title: string;
  what: string;
  status: LegalStatus;
}

/** Not published until counsel has reviewed them (TEMPA-128); see the PR's decisions. */
export const LEGAL_DOCUMENTS: LegalDocument[] = [
  {
    title: "Terms of service",
    what: "The agreement between Devleaps and the organisation that uses Tempa.",
    status: "coming-soon",
  },
  {
    title: "Privacy policy",
    what: "How Devleaps handles the personal data of the people who use Tempa and of visitors to this site.",
    status: "coming-soon",
  },
  {
    title: "Data processing agreement",
    what: "The GDPR Article 28 agreement for the customer data Tempa processes on your behalf, with the binding list of sub-processors.",
    status: "on-request",
  },
];

export const LEGAL_STATUS_LABELS: Record<LegalStatus, string> = {
  "on-request": "Available on request",
  "coming-soon": "Coming soon",
};

/** The trust pages, for the footer and the sitemap. */
export const TRUST_PAGES: { href: string; label: string }[] = [
  { href: "/security", label: "Security" },
  { href: "/sub-processors", label: "Sub-processors" },
  { href: "/privacy/collected", label: "What Tempa collects" },
  { href: "/legal", label: "Legal" },
];
