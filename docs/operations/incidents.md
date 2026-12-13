# Incidents and the status page (TEMPA-131)

How to run an incident on a Tempa installation and tell the people who use it (Devleaps runs incidents on Tempa
Cloud this way). The tools:

- **The public status page**: tempa-web `/status` (no sign-in), from `GET /v1/status` on tempa-api. Each
  component's status is the worst of its live check (the API follows `/readyz`: is the database answering)
  and the open incidents that name it. The page refreshes per request; tempa-api caches the status for 15
  seconds per replica. When tempa-api cannot be reached at all, the page says so itself.
- **Incidents**: tempa-web `/operator/incidents` (operators only), `POST /v1/operator/incidents`,
  `POST /v1/operator/incidents/{id}/updates`, or the MCP tools `create_incident` and `post_incident_update`.
  Every change is audited in the home tenant (`incident.create`, `incident.update`). The status page shows
  what operators wrote, never who. In tempa-web, **Preview** shows the entry as customers will read it;
  nothing is public until you press **Publish on the status page** (or **Publish update**) there.
- **Customer e-mail**: "Draft customer e-mail" on the incident, `POST /v1/operator/incidents/{id}/notification-draft`
  or MCP `draft_incident_notification`. tempa-api drafts it and **never sends it**: draft, don't send.
  A person sends it. The installation has no SMTP for this, and even with SMTP configured an incident
  e-mail is customer-facing, so it goes out with a human click.

Components: `api` (API: profiles, policy decisions and sign-in), `web` (admin console), `telemetry` (telemetry
and dashboards), `mcp` (MCP server and proxy).

## Severity levels

| Severity | What it means | Examples | Status page | Customer e-mail | Update cadence |
|----------|---------------|----------|-------------|-----------------|----------------|
| **SEV1**, critical | Tempa is down for most tenants, or data is at risk (a tenant can see another's data, the audit chain breaks, a secret leaked) | the API does not answer; a cross-tenant read; signing key exposed | within 15 minutes; components *outage* | yes, at once and at every status change | every 30 minutes |
| **SEV2**, major | a main function fails or is badly degraded for many tenants | policy decisions time out; sign-in fails for a provider; config sync stopped | within 30 minutes; *degraded* | yes, when confirmed and when resolved | every hour |
| **SEV3**, minor | a function is degraded for some tenants, with a workaround | dashboards stale; one tenant's webhook fails; slow profile syncs | when it affects customers; *degraded* | only the affected tenants, if they noticed | when something changes |
| **SEV4**, notice | no impact now: planned maintenance, a fixed issue to explain | a maintenance window; a past blip | optional; *operational* (a notice) | no, or with the maintenance plan | none |

Remember **developers keep working when Tempa is down**: the CLI falls back to its cached profile and
offline rules. An outage of the API stops new profiles, decisions on the server, sign-ins and the admin
console, not developers' sessions. Severity follows the customer impact, not how alarming the error looks. A
security incident (data of one tenant visible to another, a leaked secret) is **SEV1** whatever its size,
and follows the security process too (docs/security, responsible disclosure).

## Roles

One person can hold more than one role in a small incident. In a SEV1, never one person for all three.

- **Incident lead**: owns the incident from declaration to resolution. Sets and changes the severity,
  decides on rollback or failover, keeps the timeline, calls the next update. The first operator who
  confirms the problem is the lead until handing over explicitly.
- **Communications**: posts the status page updates and drafts and sends the customer e-mails, with the
  templates below. Writes for customers: what they notice, what we do, when the next update comes. No names,
  no tenant ids, no internal detail.
- **Responders**: investigate and fix, through the normal path (GitOps pull requests, the runbooks in
  operations.md). Production stays read-only unless the lead decides otherwise, with a second person
  (`pg_dump -Fc` first for any data operation).

## The process

1. **Detect and declare.** An alert, a customer or a colleague reports it. Confirm it (operator console
   *Health*, `/readyz`, the pod logs). Choose a severity and a lead. Open a channel for it.
2. **Post on the status page** (SEV1 and SEV2 always; SEV3 when customers notice): *Open an incident* in
   `/operator/incidents` with the components and the first update (template 1); check the preview, then
   publish it.
3. **Notify the customers** (SEV1, SEV2): *Draft customer e-mail*. Check the recipients (the platform owners
   of every active tenant, or only the affected ones with `tenants`), copy the subject and body into your
   own mailbox, keep the addresses in **BCC**, and send. Say in the next status update that customers were
   e-mailed.
4. **Update** at the cadence above, even when nothing changed ("still investigating"). Move the status:
   *investigating* → *identified* (the cause is known) → *monitoring* (a fix is in place) → *resolved*.
5. **Resolve** with a last update (template 3) and, for SEV1 and SEV2, a last e-mail. A resolved incident takes
   no more updates; a new problem is a new incident.
6. **Review** within 5 working days for SEV1 and SEV2: a blameless post-incident review in your knowledge base (timeline,
   cause, what went well, actions with owners). Link it in the follow-up issues.

## Templates

Write in plain English, short sentences, no blame, no internal names. Times in UTC on the status page; the
e-mail says UTC too.

**1. Investigating** (status page and first e-mail)

> We are investigating a problem with {component}: {what customers notice}. Developers keep working on the
> last profile they synced. Next update within {30 minutes / 1 hour}.

**2. Identified, monitoring** (updates)

> We found the cause: {short, non-technical cause}. {We are deploying a fix / A fix is in place and we are
> watching it.} {What still does not work, if anything.} Next update within {time}.

**3. Resolved** (last update and last e-mail)

> This is resolved since {time} UTC. {What happened in one sentence.} {What customers need to do, usually
> nothing; for example: run `tempa sync` to pick up the newest profile.} We are reviewing what happened to
> prevent it from recurring.

**4. Maintenance** (SEV4, ahead of time)

> On {date} from {time} to {time} UTC we are {doing what}. During that window {what may not work}. Developers
> keep working on their last profile.

The drafted e-mail follows the same shape: the subject is `[Tempa] {Investigating | Identified | Fix in
place, monitoring | Resolved}: {title}`, and the body has the newest update, the affected components, the
severity, the start (and resolution) time, the status page link and a reply-to line.

## Who gets the e-mail

The **platform owners** of every **active** tenant (a role on the tenant's root node; demo users left out),
or only of the tenants the draft names. That is personal data: the draft is for the operator who sends it,
the audit entry (`incident.notification_draft`) records only how many recipients there were, and the
addresses are never stored with the incident. Partners (TEMPA-168) learn about their clients through their
own platform owners; tell a partner separately when its clients are affected.

## Configuration

Nothing to configure. The status page link in the e-mail is `TEMPA_WEB_URL` + `/status`. tempa-web shows
`/status` without a session. Migration 0032 adds the `incidents` table (global, system-only row-level
security). See operations.md "Status page and incidents".
