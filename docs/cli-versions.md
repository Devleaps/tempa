# CLI version compatibility policy

Which versions of the `tempa` CLI (and so of the harness plugins, which carry it) a control plane supports, how
long, and how an old CLI is told to update (TEMPA-114). The CLI is versioned with semver and released with a
`cli-vX.Y.Z` tag ([cli.md](cli.md#releasing)); every plugin release carries the CLI of the same version.

## The policy

| | |
|-|-|
| **Supported** | Every CLI from the minimum up. The minimum is the higher of the installation's (`TEMPA_MIN_CLI_VERSION`) and the tenant's own (`min_cli_version` in its platform settings). Without either, every version is supported |
| **How long** | A release stays supported for at least **90 days after the next minor release** (0.3.0 makes 0.2.x eligible for removal 90 days later), and the latest two minor releases are always supported. Security fixes may shorten this; the release notes then say so |
| **A tenant** | May require a newer CLI than the installation (for example after a guardrail fix only newer CLIs carry), never an older one: a lower value is ignored and the installation's minimum applies |
| **Below the minimum** | `unsupported`: the CLI keeps working, and its hooks fail safe exactly as before. Tempa does not refuse a request for its CLI version, because a refusal would make every hook fail closed and stop the developer's work for something they can fix in a minute. The developer sees a notice at every session start and `tempa doctor` fails the check |
| **Below the latest** | `outdated`: a one-line notice at session start and a warning in `tempa doctor` |
| **Development builds** | `0.0.0-dev` (a build from a checkout) is never judged |

The protocol between CLI and API changes additively only: a newer API answers an older CLI the same way, so moving the minimum up is a nudge, not a compatibility break.
When a change ever needs a newer CLI to be safe, raise the minimum first, wait for the fleet view to show the
devices updated, then ship the change.

## Deprecating a version

1. **Release** the new CLI and set `TEMPA_LATEST_CLI_VERSION` to it in every environment's deployment. From then on
   older CLIs see "CLI X is available".
2. **Announce** the minimum you plan, with its date, in the release notes and to the platform owners of each
   tenant, at least 30 days ahead (90 days after the next minor, see above).
3. **Watch** the fleet (`/devices` in tempa-web, `GET /v1/devices`): `cli_version` and `update_available` per
   device; the operator console lists CLI versions over every tenant.
4. **Raise** `TEMPA_MIN_CLI_VERSION` in every environment on the date. CLIs below it see "no longer supported"
   at every session start and fail `tempa doctor`; they keep working.
5. **Remove** server-side code that only an unsupported CLI needed in a later release, never in the same one,
   and say so in its PR.

A tenant's platform owner can raise its own minimum at any time: `PATCH /v1/tenant/settings`
`{"min_cli_version": "0.3.0"}` (or the `update_tenant_settings` MCP tool); `null` returns to the
installation's minimum.

## How the CLI learns it

| Where | What |
|-------|------|
| Every request | The CLI sends `X-Tempa-Cli-Version: <version>` |
| `GET /.well-known/tempa.json` | `cli: {latest_version, min_version, package}`: the installation's policy, without a login |
| `GET /v1/profile`, `POST /v1/heartbeat` | `X-Tempa-Cli-Update: outdated; latest=X` or `unsupported; minimum=Y; latest=X` when this CLI should update, for the caller's tenant; absent when it need not (or the CLI did not send its version). The heartbeat's body adds `min_cli_version` and `cli_status` (`current`, `outdated`, `unsupported` or `unknown`) |

The CLI remembers the last answer per login (endpoint and tenant) in `~/.tempa/cache/cli-update.json`, for
as long as it is the same CLI version, so a session that uses the cached profile still shows the notice:

- **SessionStart**: one line for the developer (`systemMessage`) with the update command for the harness
  (`claude plugin marketplace update devleaps && claude plugin update tempa@devleaps`, the Copilot or Codex
  equivalent from [install.md](install.md)). The model's context is unchanged.
- **`tempa doctor`**: the `CLI version` check: the installation's minimum and latest from discovery, the
  tenant's from the remembered answer. Fails below the minimum, warns when outdated.

The pure rules are `api/tempa_api/services/cli_versions.py` and `client/src/cli-version.ts`; keep them in
step.
