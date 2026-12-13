# Legal set (drafts)

> **DRAFT, not reviewed by counsel, not published.** Nothing in this folder is in force, linked from the
> homepage or served by tempa-web. Do not send it to a customer as Devleaps' position.

Story: TEMPA-128 (epic TEMPA-E13). The epic's decision is that counsel reviews the legal texts before the first
external tenant signs up. These drafts give counsel a starting point that matches what the code and the deploy
actually do, so the review is about the law and the commercial choices, not about discovering the product.

| Document | For | Notes |
|----------|-----|-------|
| [terms-of-service.md](terms-of-service.md) | the customer (a company that runs a tenant) | B2B only; commercial choices marked `[DECIDE]` |
| [privacy-policy.md](privacy-policy.md) | the people whose data Tempa holds: customers' developers and admins, website visitors | Devleaps as controller for its own account data, as processor for the customer's |
| [dpa.md](dpa.md) | the customer, as controller | GDPR Art. 28 data processing agreement with Annexes I to III; SCC modules noted where a transfer applies |
| [sub-processors.md](sub-processors.md) | the customer | derived from the code and the deploy on 2026-11-02, updated 2026-11-15 (Microsoft 365 in use); planned ones marked |
| [counsel-checklist.md](counsel-checklist.md) | counsel | the questions counsel must answer before anything is published |

## How these drafts were made

- Facts come from the repository: `docs/operations.md` (hosting, secrets, data protection and residency),
  `docs/telemetry.md` (pseudonymisation, content opt-in, retention), `docs/auth.md` (sign-in providers),
  `docs/security/threat-model.md` and `docs/operations/backup-restore.md` (security measures, backups), and
  the code (`api/tempa_api/db/models.py` for the personal data held).
- Placeholders in `[square brackets]` are facts a person must fill in (the legal entity, addresses, contacts).
  `[DECIDE]` marks a commercial or legal choice for Devleaps' management and counsel.
- No real personal data is used anywhere; examples use `example.com`.

## Before publishing

1. Counsel answers [counsel-checklist.md](counsel-checklist.md) and marks up each document.
2. Management decides every `[DECIDE]`.
3. The final texts are published at stable URLs (a separate story; not tempa-web, not this repository's docs),
   with a version and an effective date, and the sub-processor list gets a change-notification process.
4. Only then is the `DRAFT` header removed.
