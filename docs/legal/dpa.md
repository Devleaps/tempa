# Data processing agreement (GDPR Art. 28)

> **DRAFT, not reviewed by counsel, not published.** Placeholders in `[brackets]`; `[DECIDE]` marks a choice for
> management and counsel. See [counsel-checklist.md](counsel-checklist.md).

Between **the customer** named in the order or the sign-up ("Controller") and **[Devleaps legal entity name]**,
registered with the Dutch Chamber of Commerce under number [KvK number], at [address] ("Processor", "Devleaps").
This agreement forms part of the [Terms of Service](terms-of-service.md) and applies whenever Devleaps processes
personal data on the Controller's behalf to provide Tempa.

## 1. Subject, duration, nature and purpose

1.1 Devleaps processes the personal data described in Annex I only to provide Tempa: a control plane that delivers
the Controller's standards, workflows, guardrails and context to its developers' coding tools, evaluates tool use
against the Controller's policies, records an audit trail, and reports usage and compliance metrics.

1.2 The processing lasts as long as the Controller has a tenant, and ends with the deletion in clause 11.

## 2. Instructions

2.1 Devleaps processes personal data only on the Controller's documented instructions: this agreement, the Terms,
and the Controller's configuration of its tenant (for example which nodes opt in to prompt or tool content in
telemetry, the retention of telemetry, the login policy, and who has which role). Devleaps informs the Controller
if it believes an instruction infringes the GDPR.

2.2 Where EU or member-state law requires other processing, Devleaps tells the Controller first unless that law
forbids it.

## 3. Confidentiality

Everyone at Devleaps authorised to process the personal data is bound by confidentiality. Access to production
systems is limited to the installation's operators ([operations.md](../operations.md), "Tenant lifecycle"), and
an operator's look at a tenant (the support view) is recorded in that tenant's own audit log.

## 4. Security (Art. 32)

Devleaps implements the technical and organisational measures in Annex II and keeps them appropriate to the risk.
It may change them if the level of protection does not fall.

## 5. Sub-processors (Art. 28(2) and (4))

5.1 The Controller gives general authorisation for the sub-processors in Annex III ([sub-processors.md](sub-processors.md)).

5.2 Devleaps informs the Controller of an intended addition or replacement at least [30 days] `[DECIDE]` in
advance (by e-mail to the Controller's platform owners and on the sub-processor page). The Controller may object
on reasonable data-protection grounds within that period; if the parties cannot resolve it, the Controller may
terminate the affected service without penalty `[DECIDE: refund of prepaid fees]`.

5.3 Devleaps imposes the same data-protection obligations on each sub-processor by contract and remains liable for
its sub-processors.

## 6. International transfers

6.1 Tempa's data is hosted in the EU (Annex III). Devleaps does not transfer the Controller's personal data outside
the EEA except to a sub-processor listed in Annex III, under an adequacy decision (including the EU-US Data
Privacy Framework where the recipient is certified) or the Standard Contractual Clauses (Commission Implementing
Decision (EU) 2021/914).

6.2 **SCC modules.** Controller and Devleaps are both in the EEA when the Controller is an EEA company: no SCCs
are needed between them. For an onward transfer by Devleaps to a sub-processor outside the EEA without adequacy,
Devleaps concludes **Module 3** (processor to processor). If the Controller is established outside the EEA, the
transfer of personal data from Devleaps back to the Controller falls under **Module 4** (processor to controller),
which the parties incorporate by reference `[counsel: confirm, and the UK and Swiss addenda where they apply]`.

## 7. Data subjects' rights

Devleaps helps the Controller answer requests from data subjects (access, rectification, erasure, restriction,
portability, objection), mainly through the product: platform owners can see and remove people, export the
whole tenant (`GET /v1/tenant/export`), and Devleaps can compute a person's telemetry pseudonym for a lawful
request ([operations.md](../operations.md), "Data protection and residency"). Requests Devleaps receives
directly are forwarded to the Controller without undue delay.

## 8. Assistance

Devleaps assists the Controller with security (Art. 32), breach notification (Arts. 33 and 34), data protection
impact assessments and prior consultation (Arts. 35 and 36), taking into account the nature of the processing and
the information available to Devleaps `[DECIDE: whether assistance beyond the documentation is charged]`.

## 9. Personal data breaches

Devleaps notifies the Controller without undue delay, and at the latest within [48 hours] `[DECIDE]` after
becoming aware of a personal data breach affecting the Controller's data, with what is known then (nature,
categories and approximate numbers, likely consequences, measures taken), and follows up as more is known.

## 10. Audits

Devleaps makes available the information needed to demonstrate compliance: this agreement, the security
documentation (threat model, pen-test summary once done, backup and restore procedures) and, when obtained,
certifications. The Controller may audit, or have an independent auditor audit, once a year with [30 days]
notice, at its own cost, without access to other tenants' data `[DECIDE]`.

## 11. Return and deletion

11.1 At any time, and at the end of the service, the Controller can export all of its tenant's data (one JSON
document, `docs/operations.md` "Export"). Telemetry is available as the aggregated reports in the product.

11.2 At the end of the service Devleaps deletes the tenant within [30 days] `[DECIDE]`: all its Postgres rows
including its audit log, the accounts only it used, and its telemetry in ClickHouse
([operations.md](../operations.md), "Delete"). Backups expire on their own schedule (Annex II: 7 days today);
Devleaps does not restore a deleted tenant's data from backups except on the Controller's instruction.

## 12. Liability and order of precedence

Liability follows the Terms `[DECIDE: whether the Terms' cap applies to data-protection claims]`. In a conflict
about personal data, this agreement prevails over the Terms; the SCCs, where they apply, prevail over both.

---

## Annex I: description of the processing

| | |
|---|---|
| **Controller** | The customer (its contact and its platform owners as set in the tenant) |
| **Processor** | [Devleaps legal entity name], [address], privacy contact [privacy contact] |
| **Data subjects** | The Controller's developers, team leads, administrators and auditors who use Tempa; people invited to a tenant; people who sign in to it |
| **Categories of personal data** | **Account and identity**: e-mail address, display name, the sign-in provider's subject id (for Microsoft: directory and object id), whether the e-mail is verified, last sign-in time, the authentication methods of a sign-in (for MFA rules). **Membership**: roles per node, invitations (address, inviter, status), domain join requests. **Devices**: device name, operating system, CLI and coding-tool versions, last heartbeat, the kind of AI account the coding tool uses (API key, cloud, team, personal or unknown; never a credential) and the developer's attestation that model training is off. **Audit log**: who changed what and when (the actor's e-mail). **Telemetry**: sessions, tool decisions, token usage and cost of the coding tools, pseudonymised per tenant (no e-mail, no host name in clear); prompt text and tool details only for nodes where the Controller opts in. **Work items**: issue keys and the steps of work, by name only where the Controller enables it per node. **Sign-in requests**: an e-mail address for at most a day after an e-mail link expires. **Network**: IP addresses, transiently, for rate limiting (counted per address in memory, not stored by Tempa; `[CONFIRM]` the ingress controller's access-log retention) |
| **Special categories** | None intended. Prompt content (when opted in) may contain anything a developer types; the Controller decides whether to opt in |
| **Frequency** | Continuous while the tenant exists |
| **Nature and purpose** | Hosting and delivering configuration; evaluating tool calls against the Controller's policies (the tool call is evaluated and not stored); audit logging; usage and compliance reporting; support at the Controller's request |
| **Retention** | Tenant data: until deleted by the Controller or at the end of the service. Telemetry: per the tenant's settings, by default 90 days for events and 396 days for aggregates. E-mail sign-in requests: a day after expiry. Backups: 7 days (Annex II) |

## Annex II: technical and organisational measures

Summary; the evidence is in the repository's security documentation (`docs/security/threat-model.md`, which names
the test that proves each measure).

- **Tenant isolation**: every tenant table has PostgreSQL row-level security, forced also for the table owner; a
  request sees only its tenant's rows, and every place that may see across tenants is listed and reviewed.
  Telemetry is isolated by ClickHouse row policies. The tenant is taken from signed tokens, never from client
  input.
- **Access control**: sign-in through Microsoft Entra ID, Google, GitHub or e-mail link, with a per-tenant login
  policy (allowed providers, required MFA, session length); node-scoped roles; installation operators limited to
  named people from Devleaps' own directory, with every operator look at a tenant audited in that tenant.
- **Encryption**: TLS in transit; tenant secrets envelope-encrypted (AES-256-GCM per value, data keys wrapped by a
  key that lives only in Scaleway Secret Manager); managed database storage encryption by the hosting provider
  `[CONFIRM]`.
- **Pseudonymisation and minimisation**: telemetry pseudonymised per tenant with a secret key; prompt and tool
  content dropped unless opted in, both in the API and again in the collector; reports never below team level.
- **Integrity and accountability**: an append-only, hash-chained audit log per tenant that the database itself
  protects against changes.
- **Availability and resilience**: managed PostgreSQL with automated daily backups (7 days), a tested per-tenant
  restore, proposed recovery targets ([backup-restore.md](../operations/backup-restore.md)); the developer's tool
  keeps working on its signed cached profile during an outage.
- **Secure development**: code review on every change, automated tests and type checks, secret scanning,
  dependency pinning, a threat model of the tenant boundary and an external pen test before launch
  (`[pending]`), a responsible-disclosure policy (`SECURITY.md`).
- **Deletion**: a tenant's export and complete deletion (data, audit log, telemetry) on request.

## Annex III: sub-processors

See [sub-processors.md](sub-processors.md) (version and date there).
