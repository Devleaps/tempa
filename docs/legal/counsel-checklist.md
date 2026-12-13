# Questions for counsel

> **DRAFT, not reviewed by counsel, not published.**

Counsel answers these before any text in `docs/legal/` is published (epic TEMPA-E13: legal texts are reviewed by
counsel before the first external tenant signs up). Each answer goes in the "Answer" column with the date and who
answered; the drafts are then marked up.

| # | Question | Where | Answer |
|---|----------|-------|--------|
| L-01 | Which Devleaps entity contracts with customers and is the processor? Fill the legal name, Chamber of Commerce number and address everywhere. | all | |
| L-02 | Are these terms "algemene voorwaarden" under Book 6 of the Dutch Civil Code, and how must they be provided (before or at signing, click-through) to be enforceable against B2B customers in NL and abroad? | ToS 11 | |
| L-03 | Governing law and forum (Dutch law, which court), exclusion of the CISG, and whether customers outside the EU need a different choice. | ToS 11 | |
| L-04 | Limitation of liability: the cap, exclusions, carve-outs for intent and gross negligence, and whether data-protection claims fall under the cap. | ToS 8, DPA 12 | |
| L-05 | Is the "not DLP, client-side enforcement" disclaimer (ToS 1.2) sufficient, and should it appear in the order form too? | ToS 1.2 | |
| L-06 | The statement on personal AI subscriptions (consumer terms, training): wording that informs without giving legal advice about a third party's terms. | ToS 1.3 | |
| L-07 | Are the identity providers (Microsoft Entra ID, Google, GitHub) sub-processors of Devleaps, or independent controllers chosen by the customer or user? List them accordingly. | sub-processors | |
| L-08 | SCCs: confirm no SCCs are needed between an EEA customer and Devleaps; Module 3 for onward transfers to non-adequate sub-processors; Module 4 for non-EEA customers; the UK IDTA or addendum and the Swiss amendments where customers are there. | DPA 6 | |
| L-09 | Is reliance on the EU-US Data Privacy Framework acceptable for the US sub-processors (Google, GitHub, Stripe), with SCCs as a fallback? | DPA 6, sub-processors | |
| L-10 | Sub-processor change notice period and the objection right (30 days proposed; the remedy if the parties disagree). | DPA 5 | |
| L-11 | Breach notification deadline to the controller (48 hours proposed) and what the first notice must contain. | DPA 9 | |
| L-12 | Audit rights: frequency, notice, cost, and protecting other tenants' confidentiality in a shared installation. | DPA 10 | |
| L-13 | Deletion at the end of the service (30 days proposed) and the position of backups (7 days today): is "backups expire on their schedule, never restored unless instructed" enough? | DPA 11 | |
| L-14 | The append-only audit log versus erasure requests: is Art. 17(3) (legal claims, accountability) a sound basis, and must the DPIA record it? | Privacy 4, DPA 7 | |
| L-15 | Prompt content when a customer opts in may contain anything, including special-category data: what must the DPA and the product say, and does the customer need to do a DPIA? | DPA Annex I | |
| L-16 | Pseudonymised telemetry: is it still personal data for Devleaps (we hold the key)? Confirm the privacy policy's wording and the re-identification procedure for lawful requests. | Privacy 2 | |
| L-17 | Devleaps as controller for the cross-tenant account: correct role split, and the legal bases in Privacy 3. | Privacy 1, 3 | |
| L-18 | Partner tenants (a consultancy managing a client's tenant): who is controller and processor for what, and does the partner need its own agreement with the client and with Devleaps? | ToS 2.2 | |
| L-19 | Telemetry about named people on the work board (opt-in per node): employment-law and works-council (OR, WOR art. 27) points the customer must handle, and what Tempa's terms should say. | DPA Annex I | |
| L-20 | Availability commitment and service credits (or none) for launch. | ToS 5 | |
| L-21 | Website and cookies: does tempa-web's use of only functional cookies need a banner or just a notice? | Privacy 7 | |
| L-22 | Where and how the final texts are published (stable URLs, versioning, effective dates, notice of changes). | README | |
| L-23 | Is the vulnerability disclosure "safe harbour" wording in `SECURITY.md` acceptable under Dutch criminal law and the policy of the Public Prosecution Service on coordinated vulnerability disclosure? | SECURITY.md | |
| L-24 | EU AI Act and NIS2: does anything in these texts need to change for Tempa itself (TEMPA-134 covers evidence for customers)? | all | |

## Facts counsel may want confirmed by Devleaps (not legal questions)

- The signed agreements and DPAs with Scaleway, and with Microsoft, Google and GitHub for the sign-in apps.
- Whether any ClickHouse data still lives in `fr-par` (Paris) or only in the cluster in `nl-ams`.
- Storage encryption on Scaleway RDB and Block Storage, and the ingress controller's access-log retention.
- The e-mail delivery provider (Microsoft 365 through Microsoft Graph, in use since TEMPA-196) and the billing
  provider (Stripe, built but not switched on in production).
- The proposed recovery targets (TEMPA-130) before they are promised in the terms.
