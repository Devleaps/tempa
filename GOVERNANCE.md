# Governance

Tempa is an open source project led by [Devleaps B.V.](https://www.devleaps.nl). This page says who decides
what, and how releases and support work.

## Roles

| Role             | Who                                                    | What they do                                                                  |
| ---------------- | ------------------------------------------------------ | ----------------------------------------------------------------------------- |
| **Maintainers**  | Devleaps employees named in `.github/CODEOWNERS`       | Review and merge pull requests, triage issues, set the roadmap, make releases |
| **Contributors** | Anyone who opens an issue or a pull request            | Report problems, propose and build changes, review others' work               |
| **Users**        | Everyone who runs Tempa, self-hosted or on Tempa Cloud | Use it, report what does not work, tell us what they need                     |

Devleaps owns the repository and the release process, and the Tempa name stays with Devleaps (see
[TRADEMARKS.md](TRADEMARKS.md)).

## How decisions are made

- **Day to day:** in issues and pull requests. Anyone may propose a change; a maintainer reviews it against the
  code standards, the architecture and the roadmap. A pull request is merged when CI is green, a maintainer has
  approved it and every commit is signed off ([CONTRIBUTING.md](CONTRIBUTING.md)).
- **Larger changes** (a new module, a change to the config format, the API contract or the policy engine, a new
  dependency with a licence other than the usual permissive ones) start as an issue with a short proposal, so the
  direction is agreed before the work.
- **When people disagree,** the maintainers look for consensus in the issue. When there is none, Devleaps decides
  and writes down why.
- **Open core:** everything in this repository is open source under the EUPL-1.2, and the community edition is
  everything in it, without plans or limits. Devleaps also builds closed enterprise modules and runs Tempa Cloud;
  those live outside this repository.

## Releases

- Versions follow [Semantic Versioning](https://semver.org). A merge to the default branch is released to the
  `edge` channel; a `stable` release follows about monthly.
- **Long-term support (LTS):** a new LTS release every 6 months, with security and bug fixes for 12 months.
  There is one LTS line at a time.
- Release notes list every change; breaking changes are named and come with an upgrade path.
- Security fixes follow [SECURITY.md](SECURITY.md). The channels, release branches and backports in detail:
  [docs/releases.md](docs/releases.md).

## Code of conduct

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Changing this document

Changes to this document go through a pull request that a Devleaps maintainer approves.
