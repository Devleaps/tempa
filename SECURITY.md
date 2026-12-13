# Security policy

Tempa is Devleaps' control plane for coding agents: one shared installation that keeps each company's
(tenant's) config, people, secrets, audit log and telemetry apart. We take reports about that boundary, and
about anything else in Tempa, seriously.

## Reporting a vulnerability

Report it privately, never in a public issue, pull request or chat.

- **Where**: through GitHub's
  [private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
  on this repository (the **Security** tab, then **Report a vulnerability**), or by e-mail to
  [security@devleaps.nl](mailto:security@devleaps.nl). An installation publishes its own contact in
  `/.well-known/security.txt` (RFC 9116) once `TEMPA_WEB_SECURITY_CONTACT` is set.
- **What to send**: what you found, the steps to reproduce, the affected URL or component, the impact you
  expect (in particular whether one tenant can reach another's data), and how to reach you.
- **Please do not** access, change or keep data that is not yours, degrade the service, or test production
  beyond what your own account may do. Stop at the proof and tell us.

## What happens next

| When            | What                                                                                       |
| --------------- | ------------------------------------------------------------------------------------------ |
| 3 working days  | We confirm we received it                                                                  |
| 10 working days | Our first assessment and severity                                                          |
| 90 days         | Target to fix and disclose together; sooner for critical findings, later only by agreement |

We fix on the main line and on every supported long-term-support line, request a CVE, and publish a GitHub
Security Advisory when the fixed releases are out. Customers with a Tempa Private support contract are told 7 days
before the public disclosure, under embargo. The whole process, from triage to advisory:
[docs/security/advisories.md](docs/security/advisories.md).

We credit reporters who want to be credited once the fix is out. We do not take legal action against good-faith
research that follows this policy and the rules in [docs/security/pen-test-scope.md](docs/security/pen-test-scope.md)
(no production disruption, no data of others, no social engineering).

## Scope

In scope: the code in this repository (tempa-api, tempa-web, the Helm chart and other installs, the `tempa` CLI and
its plugins), wherever it runs, and Devleaps' hosted service at `tempa.devleaps.nl`. Out of scope: the services an
installation runs on or connects to (its cloud provider, identity provider, mail service, Git host and model
providers; report those to their own makers), an installation's own configuration and operations (report those to its
operator), volumetric denial of service, and bypassing Tempa's guardrails on your own laptop (client-side by design).

## Supported versions

Until 1.0.0, only the latest release of tempa-api, tempa-web and the CLI receives security fixes. From 1.0.0, for tempa-api,
tempa-web and the Helm chart (the CLI and the plugins: their newest release):

| Version                                           | Security fixes                            |
| ------------------------------------------------- | ----------------------------------------- |
| The newest `edge` and `stable` release            | yes, in the next release                  |
| The newest long-term-support line (`release/X.Y`) | yes, for 12 months from its first release |
| The previous long-term-support line               | yes, until its 12 months end              |
| Any other version                                 | no: upgrade                               |

LTS lines, how long each gets which fixes, and which channel to run: the
[support policy](docs/releases.md#support-policy).

## More

- How a report becomes a fix and an advisory: [docs/security/advisories.md](docs/security/advisories.md), with the
  [advisory template](docs/security/advisory-template.md)
- How Tempa keeps tenants apart, threat by threat: [docs/security/threat-model.md](docs/security/threat-model.md)
- Pen-test scope and rules of engagement: [docs/security/pen-test-scope.md](docs/security/pen-test-scope.md)
