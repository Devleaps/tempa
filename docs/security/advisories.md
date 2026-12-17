# Security advisories

How Devleaps handles a vulnerability report in Tempa, from the first mail to the published advisory (TEMPA-342).
Reporters read [SECURITY.md](../../SECURITY.md); this page is for the maintainers who handle the report, and tells
Private customers what to expect. The advisory text follows [advisory-template.md](advisory-template.md).

## Roles

| Role                 | Who                                                    | Does                                                                    |
| -------------------- | ------------------------------------------------------ | ----------------------------------------------------------------------- |
| **Security lead**    | The maintainer on duty for the report (one per report) | Owns the report end to end: triage, severity, timeline, the advisory    |
| **Fixer**            | A maintainer the lead picks                            | Writes and reviews the fix and its backports in private                 |
| **Customer contact** | Devleaps account management                            | Sends the early notice to Private customers and answers their questions |

A report is never handled by one person alone: the fix gets a second maintainer's review, and the severity a
second opinion.

## 1. Intake

Reports come in through:

- **security@devleaps.nl**, a shared mailbox the maintainers read. Forward a report that reaches anyone else
  there, and do not discuss it in public channels, issues or pull requests.
- **GitHub private vulnerability reporting** on the public repository (Security, Report a vulnerability). It
  opens a draft advisory that only the maintainers and the reporter see. It is a repository setting: switch it on
  for the new public repository when it is prepared (TEMPA-344); this page does not change any setting.
- An installation's `/.well-known/security.txt`, which points to its operator's contact (for Tempa Cloud: the
  address above).

The security lead confirms receipt within **3 working days** and, for a mail report, opens a draft GitHub
Security Advisory (Security, Advisories, New draft security advisory) so everything about it lives in one private
place. Invite the reporter to the draft if they want to follow the fix.

## 2. Triage (within 10 working days)

1. **Reproduce** on a local stack or dev, never against production data and never on another customer's tenant.
2. **Score** with CVSS v4.0 (the [FIRST calculator](https://www.first.org/cvss/calculator/4.0)); record the
   vector in the draft advisory. Severity follows the score (Low, Medium, High, Critical), with one rule on top:
   **anything that lets one tenant read or change another tenant's data, or bypasses a guardrail that the control
   plane enforces, is at least High.**
3. **Affected versions:** which releases on edge, the current stable and every LTS line still in support
   ([docs/releases.md](../releases.md#support-policy)).
4. **Decide** with a second maintainer: accepted (go on), not a vulnerability (explain why to the reporter and
   close the draft), or a duplicate. Tell the reporter the outcome and the expected timeline.

## 3. Fix in private

- Work in the draft advisory's **temporary private fork** (Security advisory, Start a temporary private fork), not
  in a public branch: a public pull request discloses the issue.
- Fix on `main` first, with a test that fails without the fix. Then prepare the backports for every supported LTS
  line (`release/X.Y`; the current line gets every security fix, the previous line too while it is within its 12
  months).
- Review by a second maintainer; CI runs on the private fork's pull requests.
- Request a **CVE** from the draft advisory (GitHub is a CVE Numbering Authority); the id is reserved and stays
  private until the advisory is published.

## 4. Early notice to Private customers (embargo)

Private customers hear about a vulnerability **7 days before public disclosure** (the embargo).

- **Who:** the security contacts of every Private customer with a support contract, and the Tempa Cloud
  operators. The list of customers and their contacts lives **outside this repository** (Devleaps' customer
  records) and never appears in a commit, an issue or the advisory.
- **What:** the notice below: severity, affected and fixed versions, workarounds, the disclosure date and time
  (Europe/Amsterdam), and how to get the fix early when that is possible (for example an enterprise image built from
  the private fork for the customers on it). The notice is confidential under the customer's contract; recipients
  do not share it or act on it in public before the disclosure date.
- **Tempa Cloud** is patched before or at the disclosure.
- **Shorter or no embargo:** when the vulnerability is already public or exploited in the wild, the security lead
  shortens the embargo or skips it, and says so in the notice. The 7 days never delay a fix for an exploited issue.
- The reporter is told the disclosure date when the customers are.

### Notice template

```text
Subject: [Tempa security notice, CONFIDENTIAL until <date>] <short title> (<severity>)

A vulnerability in Tempa affects <component>. We disclose it publicly on <date, time Europe/Amsterdam>.
Please keep this notice confidential until then.

Severity: <Low|Medium|High|Critical> (CVSS v4.0 <score>, <vector>)
Affected: <versions, per channel and LTS line>
Fixed in: <versions> (released on <date>; <early access, if any>)
Workaround until you upgrade: <workaround, or "none">
What it allows: <one or two sentences, no exploit details>

Questions: reply to this message or write to security@devleaps.nl.
```

## 5. Release and disclosure (day 0)

1. Merge the fix into `main` from the private fork: the Release workflow publishes the edge release.
2. Merge the backports into the `release/X.Y` branches: each publishes an LTS patch release. Promote a stable
   release when the current stable is affected (`promote-stable.yml`, [docs/releases.md](../releases.md)).
3. Publish the GitHub Security Advisory with the CVE, written from [advisory-template.md](advisory-template.md).
   GitHub then alerts the dependants it knows about.
4. Label the fix's pull request `security` so the release notes list it under Security.
5. Tell everyone else: the Private customers again (with the published advisory), and the reporter, with the credit
   they asked for.

## 6. Afterwards

- Within 2 weeks the security lead writes a short review in Devleaps' internal records: the timeline, what went
  well, what we change (a test, a check in CI, the [threat model](threat-model.md)).
- Keep the report, the notices and the review for at least 5 years (evidence for an ISO/IEC 27001 audit).

## Timeline at a glance

| When               | What                                                                     |
| ------------------ | ------------------------------------------------------------------------ |
| Day 0 of report    | Received at security@ or through GitHub                                  |
| +3 working days    | Receipt confirmed, draft advisory open                                   |
| +10 working days   | Triage done: severity, affected versions, decision                       |
| Fix ready          | Fix and backports reviewed in the private fork, CVE reserved             |
| Disclosure −7 days | Early notice to Private customers and Tempa Cloud operators              |
| Disclosure         | Releases, advisory and CVE published, everyone told                      |
| At most 90 days    | From the report to disclosure, unless agreed otherwise with the reporter |
