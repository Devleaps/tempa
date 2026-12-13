# Releasing and publishing the plugins

Internal: how the plugin repositories are released, for maintainers of `Devleaps/tempa`. This page is not part of
the public docs site (moved out of [install.md](../install.md) in TEMPA-284, part of TEMPA-265); the public install
guide keeps only what a developer needs.

## Plugin repositories

Since TEMPA-171 the Claude Code and GitHub Copilot plugins each have a repository of their own, public since
TEMPA-110. The source stays in `Devleaps/tempa`; the repositories hold only release output.

| Repository | Marketplace file | Plugin |
|------------|------------------|--------|
| `Devleaps/tempa-claude-code` | `.claude-plugin/marketplace.json` | `tempa@devleaps`, the Claude Code plugin at the root |
| `Devleaps/tempa-copilot` | `.github/plugin/marketplace.json` | `tempa@devleaps`, the Copilot plugin at the root |

The Codex, Gemini CLI and Antigravity plugins are still released to branches of the private `Devleaps/tempa`
(`plugin-release-codex`, `plugin-release-gemini-cli`, `plugin-release-antigravity`), so the public docs and site
call them early access: a developer needs read access granted by Devleaps (TEMPA-268).

- **What a release does.** Every `cli-v*` tag runs `publish-plugin-repos.yml` after the release: it builds both
  plugins with the CLI inside, adds `plugins/repos/<harness>/` (the marketplace, a README for developers outside
  Devleaps, the core's EUPL-1.2 `LICENSE` (TEMPA-315) and `SECURITY.md`, TEMPA-110) and the CLI's `THIRD_PARTY_NOTICES.md` (every
  bundled package with its licence, written by `client/build.mjs`), refuses a tree without them or with any other
  Markdown than those, commands and skills, makes every text file public (story ids dropped, `docs/<page>.md`
  links pointed at https://tempa.devleaps.nl/docs, and the build fails when one is left, TEMPA-240), scans it with
  gitleaks (a pinned release, checked by its SHA-256; a finding stops the push), and pushes the tree as one new
  commit on the repository's `main`, with the tag `v<version>`. The commit is made in a fresh repository on top of
  the plugin repository's own `main`, so nothing of `Devleaps/tempa`'s history reaches it. `release-cli.yml`
  refuses a `cli-v*` tag that is not on `main`. `gh workflow run publish-plugin-repos.yml` publishes `main`'s
  build without a tag (the first time, for example); it refuses a version the repository already holds with a
  different tree, so a changed build needs a new version.
- **Release and checksum (TEMPA-239).** A tagged release also creates a GitHub Release `v<version>` in each
  repository, with the SHA-256 of `bin/tempa.mjs` in its notes and as `tempa.mjs.sha256`. With the repository
  variable `TEMPA_ATTEST_PROVENANCE=true` the job also attests the build provenance of `bin/tempa.mjs`
  (`actions/attest-build-provenance`, check with `gh attestation verify bin/tempa.mjs --owner Devleaps`). It is
  off: GitHub stores attestations of a private repository only on GitHub Enterprise Cloud, and `Devleaps/tempa`
  is private on the Team plan.
- **A person approves every publish.** The job runs in the environment `plugin-release`, which has a required
  reviewer, so a release waits in Actions until someone approves it ("Review deployments"). A `cli-v*` tag can
  only be created by repository admins (a tag ruleset). Changes to `.github/`, `plugins/` and the plugin build
  need a code owner's review (`.github/CODEOWNERS`) once branch protection requires it.
- **The token.** The workflow mints a short-lived token per run from a GitHub App (`actions/create-github-app-token`)
  with the secrets `TEMPA_PLUGIN_APP_ID` (the App's client ID or app ID) and `TEMPA_PLUGIN_APP_KEY` (its private
  key, PEM). The App: owned by Devleaps, no webhook, repository permission *Contents: Read and write* only
  (Metadata read comes with it), installed on *only* `Devleaps/tempa-claude-code` and `Devleaps/tempa-copilot`;
  the token is scoped again to those two repositories in the workflow, and its pushes show as the App, not a
  person. Until the App exists the workflow falls back to `TEMPA_PLUGIN_REPOS_TOKEN` (a fine-grained personal
  access token with the same scope) with a warning; delete that secret once the App works. With neither the job
  ends with a notice and pushes nothing.
- **Setting it up (repository admin, once).** The environment with its reviewer, and the tag ruleset:

  ```sh
  # Environment plugin-release: one required reviewer, deployable from main and cli-v* tags only.
  reviewer=$(gh api users/joosthofman --jq .id)
  gh api --method PUT repos/Devleaps/tempa/environments/plugin-release --input - <<JSON
  {"reviewers": [{"type": "User", "id": $reviewer}], "prevent_self_review": false,
   "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
  JSON
  gh api --method POST repos/Devleaps/tempa/environments/plugin-release/deployment-branch-policies \
    -f name='main' -f type=branch
  gh api --method POST repos/Devleaps/tempa/environments/plugin-release/deployment-branch-policies \
    -f name='cli-v*' -f type=tag
  # Only admins create, move or delete cli-v* tags.
  gh api --method POST repos/Devleaps/tempa/rulesets --input - <<'JSON'
  {"name": "cli release tags", "target": "tag", "enforcement": "active",
   "conditions": {"ref_name": {"include": ["refs/tags/cli-v*"], "exclude": []}},
   "rules": [{"type": "creation"}, {"type": "update"}, {"type": "deletion"}],
   "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]}
  JSON
  ```

  Then create the App (Settings → Developer settings → GitHub Apps, as above), install it on the two
  repositories, and add `TEMPA_PLUGIN_APP_ID` and `TEMPA_PLUGIN_APP_KEY` as secrets of the `plugin-release`
  environment.
- **Existing installs follow.** The marketplaces in `Devleaps/tempa` (`.claude-plugin/marketplace.json` and
  `.github/plugin/marketplace.json`) point at these repositories, so a developer who added `Devleaps/tempa`
  gets the next update from there without doing anything; the plugin stays `tempa@devleaps`. The
  `plugin-release` and `plugin-release-copilot` branches are still released for one transition period.
- **Access.** Both repositories are public: anyone can add the marketplace and install the plugin; using it needs
  an account on a Tempa tenant. The checklist that preceded the switch is in
  [TEMPA-110](../backlog/stories/TEMPA-110-public-plugin-repos.md#before-a-repository-goes-public). Nothing in the
  release changes a repository's visibility.
