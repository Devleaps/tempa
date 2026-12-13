# Releases, channels and long-term support

How tempa-api, tempa-web and the Helm chart are versioned and released, which channel to run, and how long a
version gets fixes (TEMPA-339). The CLI and the plugins have their own releases (`cli-v*` tags,
[cli-versions.md](cli-versions.md), [operations/plugin-release.md](operations/plugin-release.md)). The policy in
short is in [GOVERNANCE.md](../GOVERNANCE.md#releases); security fixes follow [SECURITY.md](../SECURITY.md). Which
repository releases what is under [Repositories](#repositories).

## Repositories

The core and the closed modules live in separate repositories (TEMPA-348, [modules.md](modules.md)):

| Repository                                | Releases                                                                                                    | Version                   |
| ----------------------------------------- | ----------------------------------------------------------------------------------------------------------- | ------------------------- |
| This one, the core (`Devleaps/tempa`)     | the Community images, the Helm chart, a GitHub release with SBOMs; the CLI and the plugins on `cli-v*` tags | its own, from its commits |
| Devleaps' Enterprise repository (private) | the Enterprise images: a release of the core with the enterprise modules                                    | its own, from its commits |
| Devleaps' Cloud repository (private)      | the Cloud images that Tempa Cloud runs: a release of the core with every module                             | its own, from its commits |

- **The core releases on its own.** Every merge to `main` here is a release, with the files below; nothing in this
  repository knows the closed modules. The release workflows run only in `Devleaps/tempa`: in a fork they do
  nothing, so a fork never tags or pushes images under Devleaps' names.
- **A module repository builds on a pinned core.** It names the core release it is built on in a file
  (`core.version`, a `vX.Y.Z` tag of this repository; the Cloud repository also pins the Enterprise one). Its CI and
  release check the core out at that tag, lay the module into `modules/<id>/` and build with the core's own
  Dockerfiles, test fixtures and console build ([modules.md](modules.md#where-the-modules-live)). Moving to a newer
  core is one pull request that changes the pin, opened by a workflow there.
- **Versions.** Each repository has its own semver line, from its own commits. The Enterprise and Cloud images carry
  their repository's version (what `/.well-known/tempa.json` reports as `server_version`); the core release they
  are built on is in their release notes and in the image label `nl.devleaps.tempa.core-version`.
- **Signatures.** Every image is signed by the release workflow of the repository that built it: the Community
  images and the chart by this repository's ([Verifying a release](#verifying-a-release)), the Enterprise and Cloud
  images by the module repository's, whose identity Devleaps gives to licensed customers.

## Versions

[Semantic Versioning](https://semver.org): `vMAJOR.MINOR.PATCH`. The next version comes from the Conventional
Commit subjects since the last release: a `feat` makes a minor release, anything else a patch release, and a
`BREAKING CHANGE:` footer a major one. The api image, the web image and the chart of one release always carry the
same version (chart version without the `v`).

Until the public release Tempa is `0.x`. **1.0.0** is set by hand at the public release (TEMPA-347): run the
Release workflow on `main` with the input `major` set to `1` (Actions, Release, Run workflow). The workflow refuses
a major that is not above every existing release. Do not run it before TEMPA-347.

## Images

tempa-api and tempa-web are built once per edition (TEMPA-326). The edition is the build argument `TEMPA_MODULES`
([modules.md](modules.md)):

| Edition    | Modules (`TEMPA_MODULES`)          | Images                                                                           |
| ---------- | ---------------------------------- | -------------------------------------------------------------------------------- |
| Community  | none (empty)                       | `ghcr.io/devleaps/tempa-community-api`, `ghcr.io/devleaps/tempa-community-web`   |
| Enterprise | the enterprise modules: `evidence` | `ghcr.io/devleaps/tempa-enterprise-api`, `ghcr.io/devleaps/tempa-enterprise-web` |
| Cloud      | every module (`all`)               | `ghcr.io/devleaps/tempa-cloud-api`, `ghcr.io/devleaps/tempa-cloud-web`           |

- **Which editions a release builds** follows from the modules in the tree (`scripts/release-editions.sh`):
  Community always; Enterprise where `modules/evidence` is present; Cloud where `modules/cloud` is present too.
  The public core has no `modules/`, so its Release workflow builds the Community images; the Enterprise and Cloud
  images come from the repositories that hold the modules ([Repositories](#repositories)), with the same steps
  (sign, SBOM, release).
- Every image is signed and has an SBOM and provenance ([Verifying a release](#verifying-a-release)); the SBOMs
  are assets of the GitHub release, named after the image.
- The Enterprise images run as Community until a licence lists their modules ([licence.md](licence.md)): without
  one, the evidence module is installed but inactive.
- `ghcr.io/devleaps/tempa-api` and `tempa-web` are, until the public release, **the Cloud build under its older
  name**: one build, the same digest, signed and attested under both names, so what still pulls the older names
  (such as the defaults of the chart, the single-machine install and the customer template) runs exactly what it
  ran before.
- The `image-editions` CI job builds tempa-api for each edition the tree can build and checks what it reports
  (`scripts/check-image-edition.py`): Community no modules and edition `community`, Enterprise the evidence module
  inactive without a licence, Cloud edition `cloud`. Promote to stable moves the `stable` tag of every image the
  repository releases.

To run another edition, point the installation at its images; the defaults do not change:

- Helm chart: `api.image.repository` and `web.image.repository`
  ([deploy/helm/tempa/README.md](../deploy/helm/tempa/README.md#editions)).
- Single-machine install: a `compose.override.yaml` ([deploy/compose/production/README.md](../deploy/compose/production/README.md#editions)).
- Customer template: the two `repository` values in `helm/values.yaml`
  ([deploy/customer-template/README.md](../deploy/customer-template/README.md)).

### At the public release

At the public release (TEMPA-347) the names settle:

- `ghcr.io/devleaps/tempa-api` and `tempa-web` become the **Community** images, built by the core's Release
  workflow, which has no modules.
- The Enterprise and Cloud images (`tempa-enterprise-*`, `tempa-cloud-*`) are built by the private repositories
  that hold the modules, each on the core release it pins ([Repositories](#repositories)).
- Nothing pushes the Cloud build as `tempa-{api,web}` any more. Anything that needs modules must run
  `tempa-enterprise-*` or `tempa-cloud-*` by then.

## Channels

| Channel  | What it is                                                              | Version                      | Image tags                                        | Who runs it                                                    |
| -------- | ----------------------------------------------------------------------- | ---------------------------- | ------------------------------------------------- | -------------------------------------------------------------- |
| `edge`   | Every merge to `main`                                                   | `vX.Y.Z`, the next from main | `vX.Y.Z`, `edge`, `latest`                        | Contributors, test installations that want every change        |
| `stable` | An edge release promoted after it ran on Tempa Cloud prd, about monthly | the promoted `vX.Y.Z`        | `stable` moves to it; git tag `stable-vX.Y.Z`     | Tempa Cloud prd, Community installations that want few changes |
| `lts`    | A `release/X.Y` branch: patch releases with backported fixes only       | `vX.Y.Z` on that line        | `vX.Y.Z`, `lts-X.Y`, and `lts` on the newest line | Private customers (Tempa Private), regulated installations     |

- Pin a version (`vX.Y.Z`) in production. The floating tags (`edge`, `latest`, `stable`, `lts`, `lts-X.Y`) say
  which version a channel is on; Renovate or a person turns that into a pinned upgrade.
- `latest` and the repository's "Latest release" on GitHub are always the newest edge release. A release branch
  never moves `latest`.
- The images and the chart are private packages on ghcr until the public release; their visibility is a person's
  decision in the package settings.

### Edge

`release.yml` on every push to `main`: the next version, a git tag, the images of every edition the tree holds
([Images](#images)), the chart (`oci://ghcr.io/devleaps/charts/tempa`) and a GitHub release with generated notes.
An installation that follows edge with an image updater should follow the highest `vX.Y.Z`, so an older LTS patch
never rolls it back; how Tempa Cloud's own environments follow is in
[operations.md](operations.md#releases-and-images).

### Stable

About once a month a maintainer promotes the release Tempa Cloud prd runs: Actions, **Promote to stable**
(`promote-stable.yml`), version `vX.Y.Z`. It:

1. checks that the tag and the GitHub release exist, and that the version is not older than the current stable
   one (input `allow_older` to move stable back on purpose);
2. points the `stable` tag of every image the repository releases ([Images](#images); in the public core the
   Community images) at that release's images (the same digests: nothing is rebuilt, signatures and attestations
   still apply; an image the release does not have, such as an edition from before the editions, is skipped);
3. tags the commit `stable-vX.Y.Z` and renames the GitHub release to `vX.Y.Z (stable)` with a "Stable channel"
   line on top of its notes.

`dry_run` checks and prints without changing anything. There is no schedule: promotion is a person's decision,
SaaS prd first.

### LTS

An LTS line is a branch `release/X.Y`, cut from the newest release of `X.Y` on `main`:

1. Actions, **Cut a release branch** (`cut-release-branch.yml`), version `vX.Y.Z`. It refuses a tag that is not
   on `main`, not the newest of its line, or a line that has a branch already. `dry_run` only checks.
2. A maintainer then protects `release/X.Y` like `main` (repository settings: pull requests only, required
   checks) and creates the label `backport-X.Y` (see [Labels](#labels)).
3. From then on, every push to `release/X.Y` (a merged backport) releases `vX.Y.(Z+1)` with the images tagged
   `vX.Y.Z`, `lts-X.Y` and, while it is the newest line, `lts`. The GitHub release is not marked latest.
4. `main` moves on: once `release/X.Y` exists, main's next release is at least `vX.(Y+1).0`, so main and the line
   never compete for a version (`scripts/release-version.sh`).

## Support policy

The policy starts at **1.0.0** (TEMPA-347). Until then Tempa is `0.x`: only the newest edge release gets fixes, and
no LTS line is cut.

- **A new LTS line every 6 months**, cut from the stable release of that moment.
- **12 months of fixes** for each LTS line, counted from its first release.
- **One LTS line at a time** receives backports: the newest line gets security and bug fixes. The previous line
  only gets security fixes for the rest of its 12 months, which gives a Private customer 6 months to move to the
  new line. After 12 months a line gets nothing; its branch stays for reference.
- **Edge and stable** get fixes by moving forward: the fix is in the next release. Only the newest stable release
  is supported.
- What goes into an LTS line: security fixes, fixes for bugs that lose data or block work, and fixes needed to
  keep it installable (a base image, a dependency with an advisory). No features, no behaviour changes, no
  configuration changes beyond what a fix needs.
- **Migrations:** an LTS line does not get new migrations, because a backported migration would have to exist with
  the same revision on `main` too. A fix that needs a schema change goes to the next line, or is decided case by
  case and documented in the release notes. See [Upgrades](#upgrades).

The LTS lines in support, with their dates, are listed in each line's first GitHub release.

## Upgrades

An installation moves forward one release at a time or several at once (an LTS customer jumps from one line to the
next), and during a rolling upgrade the old release still runs against the database that the new release's
migrations changed. So every release must run on the schema of the release after it.

### Expand and contract

A schema change that removes or renames something comes in two releases (TEMPA-340):

1. **Expand** (release N): add the new column or table, write both, read the new one. Nothing is dropped or renamed.
   A rename is "add the new name, copy the data, use the new name".
2. **Contract** (release N+1 or later, after every supported release stopped reading it): drop the old column or
   table.

A migration that drops or renames a column or table in its `upgrade()` therefore needs a comment on that operation:

```python
# contract: safe because v0.52.0 stopped reading users.nickname (expand in 0066)
op.drop_column("users", "nickname")
```

The `migration-lint` CI job (`scripts/check-migrations.py`) fails a pull request whose new migrations have
`op.drop_column`, `op.drop_table`, `op.rename_table`, `op.alter_column(..., new_column_name=...)` or an `op.execute`
with `DROP COLUMN`, `DROP TABLE`, `RENAME COLUMN` or `RENAME TO` in `upgrade()` without that comment. The reviewer
checks the reason: the release named there must be older than the oldest release still supported (the current LTS
line included), or the drop waits. `downgrade()` is not checked. Existing migrations are not checked again.

Never edit a migration that has shipped, and keep migrations idempotent (`IF NOT EXISTS`), see the Postgres rules.

### The upgrade test

The `upgrade` CI job (`scripts/upgrade-test.sh`) runs on pull requests that touch the migrations, the install and
upgrade files, the chart, the Dockerfiles, `tempa-admin`, or the release workflow, and on every push to `main`:

1. It installs the newest release on the base branch (and, once there is an LTS line, the newest LTS release too)
   with the single-machine install exactly as that release shipped it (`deploy/` from the release's tag, its images
   from ghcr; built from the tag when they cannot be pulled).
2. It seeds it: the first platform owner (`install.sh` runs `tempa-admin bootstrap-owner`), a published config, a
   logged-in device and a few decisions.
3. It upgrades the way an operator does: this change's `deploy/` over the old one (the `.env` stays) and
   `upgrade.sh ci` with this change's images.
4. It checks: `tempa-admin upgrade-check` and `tempa-admin doctor --offline`, `/readyz` with row-level security and
   the app role, the same decisions as before the upgrade, the profile still on the seeded config, the device's
   refresh token still working, and tempa-web answering.

Run it locally with Docker and both sets of images present: `scripts/upgrade-test.sh v0.51.0`.

The `upgrade-helm` CI job (`scripts/upgrade-test-helm.sh`) does the same through the Helm chart, in kind, on pull
requests that touch the migrations, the chart, the Dockerfiles, `tempa-admin`, the e2e runner or the release
workflow, and on every push to `main`:

1. It installs the previous release's chart (`oci://ghcr.io/devleaps/charts/tempa`, or the chart from the release's
   tag when that version was never published) with that release's images and its own `deploy/helm/ci/kind.yaml`.
2. It seeds it: `tempa-admin bootstrap-owner`, a published config (the e2e test's: the fixture with the real policy
   bundles, as that release had them), a logged-in device and a few decisions.
3. It runs `helm upgrade` with this change's chart and images.
4. It checks: `helm test`, `tempa-admin upgrade-check` and `doctor --offline` in the api pod, `/readyz` with
   row-level security and the app role, the same decisions, the profile on the seeded config, the first owner's
   invitation, and the device's refresh token.
5. It runs the headless end-to-end test against the upgraded installation with the device seeded before the
   upgrade (`e2e/run.py --harness simulated --endpoint ... --credentials ...`): the plugin's hooks through the CLI,
   the rendered files, the deny with its reason and the guidance, and the deny read back through tempa-api.

Run it locally against a kind cluster that has both sets of images loaded:
`UPGRADE_TEST_E2E=1 scripts/upgrade-test-helm.sh v0.52.2` (it uses the namespace `tempa` and port 8000).

## Backports

The backport bot is `backport.yml`, our own: no third-party app or token.

1. Label a pull request into `main` with `backport-X.Y`, before or after it is merged. Several labels backport to
   several lines.
2. When it is merged (or when the label is added to a merged pull request), the bot cherry-picks its merge commit
   (`git cherry-pick -x`) onto `backport/<pr>-to-X.Y` from `release/X.Y` and opens a pull request
   `[X.Y] <title>` into `release/X.Y` with the GITHUB_TOKEN, and links it in a comment on the original.
3. **Close and reopen the backport pull request** to start CI and the sign-off check on it: GitHub does not start
   workflows for pull requests that the GITHUB_TOKEN opens. Review and merge it like any other; the merge releases
   the patch.
4. On a conflict, or when the change touches `.github/workflows/` (which the GITHUB_TOKEN may not push), the bot
   comments on the original pull request with the commands to do it by hand. A label for a line that has no branch
   gets a comment too; a backport branch that exists already is left alone, so relabelling does nothing twice.

The git side (which labels name a line, the branch, the cherry-pick) is `scripts/backport.sh`, tested by
`scripts/test-backport.sh` in CI; the workflow only pushes, opens the pull request and comments.

**Sign-off.** The sign-off check (`REQUIRE_SIGNOFF`, `scripts/check-signoff.sh`) looks for a `Signed-off-by` with the
commit author's e-mail address. A squash merge on `main` keeps the pull request's author and, in its message, the
`Signed-off-by` lines of the commits it squashed; the cherry-pick keeps both, and `github-actions[bot]` is only its
committer. So a backport passes the check exactly when the original pull request did. The bot never adds a
`Signed-off-by` of its own: a commit that has none (from before the check, for example) fails it, and its backport
waits for its author's sign-off (`git commit --amend -s` by the author on the backport branch).

Fix on `main` first and backport; only a fix that does not apply to `main` any more is made directly on a pull
request into `release/X.Y`.

## Release notes

Every release gets GitHub's generated release notes (`gh release create --generate-notes`): the pull requests
merged since the previous release **on the same line** (main's previous release for edge, the line's previous
patch for LTS), grouped by label as configured in [`.github/release.yml`](../.github/release.yml):

| Section          | Label             |
| ---------------- | ----------------- |
| Breaking changes | `breaking-change` |
| Security         | `security`        |
| Features         | `enhancement`     |
| Fixes            | `bug`             |
| Other changes    | anything else     |

A pull request with `skip-changelog` is left out. A breaking change names its upgrade path in the pull request
description, so it reaches the notes. Above the generated list each release names its channel, its images and its
chart version.

## Labels

Labels are created by a person, not by a workflow:

```sh
gh label create breaking-change --color B60205 --description "Breaking change: named in the release notes"
gh label create skip-changelog --color EDEDED --description "Left out of the release notes"
gh label create backport-X.Y --color 5319E7 --description "Backport to release/X.Y after merge"   # per LTS line
```

In this repository `security`, `enhancement`, `bug`, `breaking-change` and `skip-changelog` exist already; a new
repository (TEMPA-344) needs the first two commands too. `backport-X.Y` is created when its line is cut, and removed
when the line goes out of support.

## The public repository until the switch

Until the public release (TEMPA-347) the public repository is not worked on directly: Devleaps' internal repository
is the source, and a maintainer fills the public one from it (TEMPA-344). A sync:

1. exports the public snapshot of one internal commit (`scripts/public_snapshot.py`: without the closed modules and
   the internal material, checked with the denylist and gitleaks; a hit stops the sync);
2. replaces the public repository's tree with it in **one commit**, `sync from Devleaps/tempa <sha>`, so no history of
   the internal repository reaches the public one;
3. pushes it to the public repository's `main` only while that repository is still private (checked before and after
   the push).

The closed modules go to their own private repositories in the same sync, each with a proprietary licence. Rerun the
sync after every merge that should reach the public repository, at least before each review of it; the internal
repository's sync script documents its use. The public repository's CI runs on each sync commit. It has no release
yet, so its upgrade tests are skipped (no `v*` tag) until it makes its own first release.

The snapshot carries the release workflows too (TEMPA-348), so the core can release on its own. They run only in the
repository named `Devleaps/tempa`: while that is the internal repository, it releases as before (every edition,
since it holds the modules), and the copy releases nothing. At the switchover (TEMPA-349) the names swap, the copy
becomes `Devleaps/tempa` and releases the core, and the module repositories start building on its releases. The
first release there should continue the version line: tag the first commit with the internal repository's last
`vX.Y.Z` before the first push to `main`, so the next release is above it.

## Verifying a release

Every release's images and chart are signed, and every image carries an SBOM and build provenance (TEMPA-341):

| What                                  | How                                                                                                                                                                             |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Signature of each image and the chart | cosign, keyless: the Release workflow's GitHub OIDC identity, certificate from Sigstore's Fulcio                                                                                |
| SBOM of each image                    | syft, SPDX JSON: a signed cosign attestation (`spdxjson`) on the image, and an asset of the GitHub release                                                                      |
| Build provenance                      | SLSA provenance from buildx (`mode=max`) inside the image index                                                                                                                 |
| GitHub artifact attestations          | provenance and SBOM through `actions/attest-build-provenance` and `actions/attest-sbom`, **from the public release on** (our GitHub plan has them for public repositories only) |

The release workflow runs the same `cosign verify` checks before it publishes the release, so a release that cannot be
verified fails. Signing writes an entry to Sigstore's public transparency log (Rekor): the image digest, the
repository and the workflow that signed it are public there, even while the images themselves are private.

Verify by digest in production; a tag can move. While the packages are private, log in first
(`docker login ghcr.io` with a token that may read packages).

```sh
IMAGE=ghcr.io/devleaps/tempa-community-api   # and tempa-community-web, tempa-api, tempa-web
VERSION=v0.52.0
IDENTITY='^https://github\.com/Devleaps/tempa/\.github/workflows/release\.yml@refs/heads/(main|release/[0-9]+\.[0-9]+)$'
ISSUER=https://token.actions.githubusercontent.com

# The signature: signed by our Release workflow on main or a release branch, nothing else.
cosign verify "$IMAGE:$VERSION" --certificate-identity-regexp "$IDENTITY" --certificate-oidc-issuer "$ISSUER"

# The SBOM, verified, written to a file.
cosign verify-attestation "$IMAGE:$VERSION" --type spdxjson \
  --certificate-identity-regexp "$IDENTITY" --certificate-oidc-issuer "$ISSUER" \
  | jq -r .payload | base64 -d | jq .predicate > tempa-api.spdx.json

# The build provenance (inside the signed image index).
docker buildx imagetools inspect "$IMAGE:$VERSION" --format '{{ json .Provenance }}'

# The chart.
cosign verify ghcr.io/devleaps/charts/tempa:${VERSION#v} \
  --certificate-identity-regexp "$IDENTITY" --certificate-oidc-issuer "$ISSUER"

# From the public release on: GitHub's attestations.
gh attestation verify "oci://$IMAGE:$VERSION" --repo Devleaps/tempa
gh attestation verify "oci://$IMAGE:$VERSION" --repo Devleaps/tempa --predicate-type https://spdx.dev/Document/v2.3
```

The Enterprise and Cloud images are verified the same way, with the identity of the release workflow of the
repository that built them ([Repositories](#repositories)) instead of this one's.

`stable` and `lts` point at the same digests as the release they follow (`promote-stable.yml` checks it), so the
same signature holds for them. To enforce signatures in a cluster, give the identity and issuer above to an admission
policy (Sigstore policy-controller, or Kyverno's `verifyImages`).

## Mirroring to a private registry

Installations that may only pull from their own registry mirror a release there. Copy the signatures and
attestations with the images, so the mirror can be verified the same way:

```sh
# Everything at once: the image index, its signatures and attestations (cosign signs digests, so they stay valid).
cosign copy ghcr.io/devleaps/tempa-api:v0.52.0 registry.example.com/tempa/tempa-api:v0.52.0
cosign copy ghcr.io/devleaps/tempa-web:v0.52.0 registry.example.com/tempa/tempa-web:v0.52.0
cosign copy ghcr.io/devleaps/charts/tempa:0.52.0 registry.example.com/charts/tempa:0.52.0

# Azure Container Registry: import the image (same digest), then add the signatures and attestations.
az acr import --name myregistry --source ghcr.io/devleaps/tempa-api:v0.52.0 --image tempa/tempa-api:v0.52.0 \
  --username <github-user> --password <token-with-read:packages>
cosign copy --only=sig,att ghcr.io/devleaps/tempa-api:v0.52.0 myregistry.azurecr.io/tempa/tempa-api:v0.52.0

# Or crane (go-containerregistry): the image index only, same digest; add the signatures with cosign copy as above.
crane copy ghcr.io/devleaps/tempa-api:v0.52.0 registry.example.com/tempa/tempa-api:v0.52.0
```

Then verify against the mirror with the commands above and `IMAGE=registry.example.com/tempa/tempa-api`: the
identity stays Devleaps' Release workflow. Point the chart at the mirror with `api.image.repository` and
`web.image.repository` in the Helm values, and the single-machine install with `TEMPA_IMAGE_REGISTRY`.

## Files

| File                                       | What                                                                                                      |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------------- |
| `.github/workflows/release.yml`            | edge and LTS releases: version, tag, signed images with SBOM and provenance, signed chart, GitHub release |
| `.github/workflows/promote-stable.yml`     | promote a release to `stable`                                                                             |
| `.github/workflows/cut-release-branch.yml` | start an LTS line                                                                                         |
| `.github/workflows/backport.yml`           | the backport bot                                                                                          |
| `.github/release.yml`                      | release note categories                                                                                   |
| `scripts/release-version.sh`               | the version rules, the current stable release and the checks for a new line (tested by `scripts/test-release-version.sh` in CI) |
| `scripts/backport.sh`                      | the backport bot's git side (tested by `scripts/test-backport.sh` in CI, with the sign-off check)         |
| `scripts/release-editions.sh`              | the editions a tree releases, from its modules (tested by `scripts/test-release-editions.sh` in CI)       |
| `scripts/check-image-edition.py`           | what an image of each edition must report (the `image-editions` CI job)                                   |
| `.github/workflows/release-cli.yml`        | the CLI and the plugins, on a `cli-v*` tag ([operations/plugin-release.md](operations/plugin-release.md)) |
