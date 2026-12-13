# Terms of Service

> **DRAFT, not reviewed by counsel, not published.** Placeholders in `[brackets]`; `[DECIDE]` marks a commercial or
> legal choice for management and counsel. See [counsel-checklist.md](counsel-checklist.md).

These terms govern the use of Tempa, provided by **[Devleaps legal entity name]**, registered with the Dutch
Chamber of Commerce under number [KvK number], at [address] ("Devleaps", "we"), to the business that orders or
signs up for it ("Customer", "you").

## 1. The service

1.1 Tempa is a control plane for AI coding tools. It delivers your organisation's standards, workflows, policies
and context to your developers' coding tools (through the `tempa` command-line tool and its plugins), evaluates
tool use against your policies, keeps an audit trail and reports on use and compliance.

1.2 **What Tempa is not.** Tempa is guardrails and standards with an audit trail for teams acting in good faith.
It is not data-loss prevention: enforcement on a developer's computer happens on that computer and can be
switched off by someone with control over it. Where you need enforcement a developer cannot remove, combine
Tempa with your device management (for example the coding tool's managed settings).

1.3 Tempa does not provide AI models. Your developers' coding tools use the model provider and the account you or
they choose (for example Anthropic, GitHub or a cloud provider), under that provider's terms. Personal
subscriptions of AI providers may fall under consumer terms that allow model training on your code; Tempa can
inform and enforce your account policy but cannot change the provider's terms.

1.4 B2B only. Tempa is offered to businesses, not consumers. The person accepting these terms confirms they may
bind the Customer.

## 2. Accounts, tenants and partners

2.1 You get a tenant: your organisation's own space in Tempa. Your platform owners manage who has access and what
they may do. You are responsible for the people you give access, and for keeping sign-in credentials safe.

2.2 A partner (for example a consultancy) may manage a tenant for you when you agree to it; what a partner can see
and do is described in the product documentation. `[DECIDE: partner terms as a separate agreement]`

## 3. Your content and data

3.1 Your configuration, policies, content and data remain yours. You give us the rights needed to host, process
and deliver them to provide the service.

3.2 We process personal data on your behalf under the [Data Processing Agreement](dpa.md), which forms part of
these terms. Our own processing as a controller (for example account administration and billing) is described in
the [Privacy Policy](privacy-policy.md).

3.3 You can export your tenant's data at any time. When your subscription ends we delete your tenant as described
in the DPA.

## 4. Acceptable use

You will not: use Tempa to break the law or others' rights; try to access another customer's tenant or data,
probe or break Tempa's security outside the rules of our security policy (`SECURITY.md`), or overload the service;
resell or offer Tempa to third parties outside a partner agreement; or put content in Tempa you have no right to
use. We may suspend a tenant that does, with notice where reasonable.

## 5. Availability and support

5.1 We aim for [DECIDE: availability target, for example 99.5% per month, excluding planned maintenance], and
publish incidents on [status page, TEMPA-131]. Developers' tools keep working on their last signed profile when
Tempa cannot be reached.

5.2 Support: [DECIDE: channels, hours, response times].

5.3 Backups and recovery are described in our documentation (proposed recovery targets: `[DECIDE]`, see
`docs/operations/backup-restore.md`).

## 6. Fees and payment

[DECIDE: plans, seat counting, billing period, invoicing or card payment, price changes with notice, taxes, late
payment.] Payment processing will be done by Stripe once billing is introduced (listed as a planned
sub-processor).

## 7. Term and termination

[DECIDE: subscription term, renewal, notice period.] Either party may terminate for a material breach not cured
within [30 days] of notice. On termination your access ends, you can export your data during [30 days], and we
then delete it.

## 8. Warranties and liability

8.1 We provide Tempa with reasonable care and skill. Tempa supports your policies; it does not guarantee that no
unwanted action by a coding tool or a developer will ever occur (see 1.2).

8.2 [DECIDE with counsel: limitation of liability (cap, for example fees paid in the previous 12 months),
exclusions (indirect damage, lost profits, lost data beyond restoring from backup), carve-outs (intent or gross
negligence), and whether data-protection claims fall under the cap.]

## 9. Confidentiality and security

Each party keeps the other's confidential information confidential. We keep tenants apart and protect your data
as described in the DPA's Annex II. Vulnerability reports: see `SECURITY.md`.

## 10. Changes

We may change these terms with [30 days] notice by e-mail to your platform owners; changes that reduce your rights
materially let you terminate before they apply. `[DECIDE]`

## 11. Law and disputes

[DECIDE with counsel: Dutch law; the competent court in [city]; exclusion of the Vienna Sales Convention; whether
the Dutch "algemene voorwaarden" rules (Book 6 Dutch Civil Code) require these terms to be provided before or at
the conclusion of the contract.]
