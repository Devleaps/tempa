# Sub-processors

> **DRAFT, not reviewed by counsel, not published.**

Version: draft 0.2, 2026-11-15. Derived from the code and the deploy (`docs/operations.md`, `deploy/`, `api/`),
not from contracts: counsel and Devleaps check each entry against the signed agreements (see
[counsel-checklist.md](counsel-checklist.md)).

Devleaps ("we") uses the following sub-processors to provide Tempa to customers. The [DPA](dpa.md) says how we
add or replace one (prior notice, right to object).

## In use

| Sub-processor | Service used by Tempa | Data processed | Location | Transfer mechanism |
|---------------|----------------------|----------------|----------|--------------------|
| Scaleway SAS (France) | Kubernetes hosting (Kapsule), managed PostgreSQL (RDB) and its backups, Secret Manager, Block Storage (the telemetry database's volume), container networking | All customer data: config, accounts and roles, devices, audit log, encrypted tenant secrets, pseudonymised telemetry | EU: `nl-ams` (Amsterdam); `[CONFIRM]` whether any ClickHouse data still lives in `fr-par` (Paris) | None needed (EEA) |
| Microsoft Ireland Operations Ltd (Microsoft 365: Exchange Online through Microsoft Graph) | Invitations and sign-in links by e-mail (TEMPA-063, TEMPA-064), sent as a Devleaps mailbox (TEMPA-196, `docs/operations.md` "Outgoing mail (Microsoft Graph)"); production sets `TEMPA_MAIL_TRANSPORT=graph` | E-mail address, the invitation or sign-in message (not kept in the mailbox's Sent Items) | EU Data Boundary `[CONFIRM]`; the public page says "EU and US" until confirmed | EU-US Data Privacy Framework (Microsoft Corp.) and SCCs `[CONFIRM]` |

## Identity providers (used when a customer or its people choose them)

These sign people in. Each runs its own service under its own terms; whether they are sub-processors of Devleaps
or independent controllers chosen by the customer is a question for counsel (checklist item L-07). Tempa
receives from them only what sign-in needs: a stable subject id, the e-mail address and whether it is verified,
the display name, group ids (Entra), and the authentication methods (for MFA rules).

| Provider | When | Location | Transfer mechanism if a sub-processor |
|----------|------|----------|----------------------------------------|
| Microsoft Ireland Operations Ltd (Microsoft Entra ID) | Microsoft sign-in, always offered; Devleaps' app registration | EU Data Boundary `[CONFIRM]` | EU-US Data Privacy Framework (Microsoft Corp.) and SCCs `[CONFIRM]` |
| Google Ireland Ltd / Google LLC (Google sign-in) | when the installation enables Google sign-in | US and EU | DPF or SCC module 3 `[CONFIRM]` |
| GitHub, Inc. (GitHub sign-in) | when the installation enables GitHub sign-in | US | DPF or SCC module 3 `[CONFIRM]` |

## Not yet in use (planned)

Listed so customers are not surprised; each is added to "In use" with notice under the DPA before it processes
customer data.

| Sub-processor | Planned use | Data | Location | Transfer mechanism |
|---------------|-------------|------|----------|--------------------|
| Stripe Payments Europe, Ltd. (Ireland) | Billing (TEMPA-073): built, not switched on; production sets no Stripe keys (`TEMPA_STRIPE_*`) | The billing contact, company and payment data; seat counts | EU and US (Stripe, Inc.) | DPF or SCC module 3 `[CONFIRM]` |

## Not sub-processors

For clarity, these appear in Tempa but do not process customer data on Devleaps' behalf:

- **The customer's own integrations**: a tenant's Git host (GitHub, GitLab, Azure DevOps, Bitbucket or its
  own server) from which Tempa reads its config, and the MCP servers a tenant configures (for example a
  knowledge base). The customer chooses and contracts them; Tempa connects with the customer's credentials.
- **The AI model provider of the developer's coding tool** (Anthropic for Claude Code, GitHub for Copilot,
  and others). Tempa does not call any model provider on the server; prompts go from the developer's tool to
  the provider the customer chose. Tempa receives telemetry about sessions (pseudonymised; prompt and tool
  content only when the customer opts in per node).
- **GitHub Container Registry**: hosts Tempa's software images; no customer data.

## Changes

| Date | Change |
|------|--------|
| 2026-11-02 | First draft (TEMPA-128) |
| 2026-11-05 | The e-mail delivery provider is Microsoft 365 through Microsoft Graph (TEMPA-196) |
| 2026-11-15 | Microsoft 365 moved to "In use": production sends mail through Microsoft Graph. Stripe stays planned: billing is built but not switched on in production. The public page shows this version and date (TEMPA-284). To do by hand: notify existing customers as the DPA requires |
