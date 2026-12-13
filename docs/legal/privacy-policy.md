# Privacy policy

> **DRAFT, not reviewed by counsel, not published.** Placeholders in `[brackets]`; `[DECIDE]` marks a choice for
> management and counsel. See [counsel-checklist.md](counsel-checklist.md).

**[Devleaps legal entity name]** ("Devleaps", "we"), [address], Chamber of Commerce [KvK number], provides Tempa,
a control plane for AI coding tools used by companies ("customers"). This policy explains what personal data
Tempa handles, for whom, and your rights. Contact: [privacy contact].

## 1. Two roles

- **For the customer (processor).** Most data in Tempa belongs to the company you work for or with: your account
  in its tenant, your roles, your devices, the audit log of changes you make and the usage telemetry of your
  coding tools. Your company decides what is collected (within what Tempa can do) and why. We process it on its
  behalf under a data processing agreement. For questions or requests about that data, contact your company
  first; we help it answer.
- **For ourselves (controller).** We decide about a small set of data: the account you sign in with across
  tenants (so one person with access to several companies' tenants has one account), security and abuse
  prevention, communication with customers' contacts, and billing contacts once billing exists.

## 2. What we handle

| Data | Source | Why | Kept |
|------|--------|-----|------|
| E-mail address, name, the sign-in provider's id for you (Microsoft, Google, GitHub or an e-mail link), last sign-in | your sign-in | to sign you in and keep one account across the tenants you belong to | while you have access to a tenant; deleted when no tenant uses your account any more |
| Roles, invitations, join requests | your company's admins, your sign-in | to give you the access your company decided | until your company removes it or its tenant is deleted |
| Device name, operating system, tool versions, last contact, the kind of AI account your coding tool uses (never a credential) and your attestation that model training is off | the `tempa` tool on your computer | to deliver your company's settings and show it which devices are up to date | until your company removes the device or its tenant is deleted |
| Usage telemetry of your coding tools: sessions, tool decisions, tokens and cost | the `tempa` tool and your coding tool | to show your company use and compliance per team | per your company's setting, by default 90 days for events and 396 days for totals. **Pseudonymised**: your e-mail and computer name are replaced by a code before storage. Prompt text and tool details only if your company switched that on for your team |
| The audit log of changes you make in Tempa | your actions | accountability and security for your company | while your company's tenant exists; it cannot be edited, also not for one person (see 4) |
| An e-mail address you ask a sign-in link for | you | to send the link | at most a day after the link expires |
| IP address | your connection | to protect the service against abuse (rate limits) | not stored by Tempa `[CONFIRM ingress logs]` |

We do not sell personal data, do not use it for advertising, and do not use it to train AI models. Tempa does not
send your prompts to any AI provider; your coding tool talks to the provider your company chose.

## 3. Legal bases (where we are the controller)

- Performance of the contract with your company, and our legitimate interest in providing a secure service to it
  (account, security, abuse prevention) (Art. 6(1)(b) and (f) GDPR) `[counsel: confirm bases]`.
- Legal obligations (for example tax records for billing) (Art. 6(1)(c)).

## 4. Your rights

You can ask for access, correction, deletion, restriction, portability, and object to processing based on
legitimate interest. For data we process for your company, we pass your request on to it and help it answer. One
limit: the audit log is append-only by design, to prove what happened; a request to erase one person cannot remove
past entries while the tenant exists. `[counsel: confirm this is covered by Art. 17(3)]` You may also complain to
the Dutch Data Protection Authority (Autoriteit Persoonsgegevens) or the authority where you live.

## 5. Where the data is and who helps us

Tempa runs in the EU (Scaleway, Amsterdam). The companies that help us are listed in the
[sub-processor list](sub-processors.md); transfers outside the EEA, if any, use an adequacy decision or the
Standard Contractual Clauses.

## 6. Security

Tenants are kept apart in the database itself, secrets are encrypted, telemetry is pseudonymised, and the audit
log is tamper-evident. We publish how to report a vulnerability (`/.well-known/security.txt`).

## 7. Website

[DECIDE: if the public website uses analytics or cookies, describe them here; tempa-web sets only functional
cookies (the signed session, the theme choice)].

## 8. Changes

We update this policy when Tempa changes; the version and date are at the top `[add on publication]`.
