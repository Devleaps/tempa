# Spike: which Claude account does a Claude Code session use? (TEMPA-132)

Status: done · Date: 2026-11-01 · Story: [TEMPA-132](../backlog/stories/TEMPA-132-subscription-check.md) ·
Epic: [TEMPA-E13](../backlog/EPIC-E13.md) · Guidance for developers: [accounts.md](../accounts.md)

## Question

Personal Claude accounts (Free, Pro, Max, Ultra) fall under Anthropic's consumer terms: Anthropic trains on
their data when the developer's model-training setting is on, and keeps it for five years then (30 days when
it is off). Team and Enterprise seats, API keys and the cloud providers are commercial: no training, 30 days.
What can the Tempa CLI, running as a Claude Code hook, see about the account a session uses, **from
documented, non-secret signals only**? And can it see the training setting?

Ground rules for the answer: no credential store (macOS Keychain, `~/.claude/.credentials.json`), no token or
key value, no undocumented file (such as the account fields in `~/.claude.json`), nothing that is personal data
(an e-mail address, an account UUID). Every signal below is used for its presence or for a documented
enumeration value, never for a secret's content.

## Answer in short

- **The kind of credential is observable; the plan behind a claude.ai login is not.** Claude Code documents
  which credential it uses (`claude auth status`, environment variables, managed settings), so Tempa can tell
  *cloud provider*, *API key* and *Claude subscription login* apart with good confidence. It cannot tell a
  personal Pro or Max subscription from a Team or Enterprise seat: no documented field carries the plan.
- **Team or Enterprise is provable only when the company pins it.** Managed settings with `forceLoginOrgUUID`
  make Claude Code refuse claude.ai logins outside the listed organisations at startup. Tempa reads that file
  (a documented, non-secret system file) and then reports a claude.ai login as `team_or_enterprise`.
- **`personal` is never detected today.** No documented signal says "this is a Pro or Max plan", so an
  unpinned subscription login is `unknown` (signal `subscription`), not `personal`. The kind stays in the model
  for the day Anthropic documents a plan signal.
- **The training setting is not observable.** It lives in the developer's claude.ai privacy settings and no
  documented Claude Code surface (CLI, hooks, OTEL, settings) exposes it. The check is therefore an
  **attestation**: `tempa attest --no-training`, recorded per device, never a detection.

## Signals

Claude Code's documented credential precedence ([authentication](https://code.claude.com/docs/en/authentication#authentication-precedence)):
cloud provider variables, then `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY`, `apiKeyHelper`,
`CLAUDE_CODE_OAUTH_TOKEN`, Anthropic profiles, and last the subscription OAuth login from `/login` ("the
default for Claude Pro, Max, Ultra, Team, and Enterprise users"). A signed-in Claude apps gateway outranks all
of them.

| Signal | What it says | Documented | Secret? | Confidence | Tempa uses it |
|--------|--------------|------------|---------|------------|---------------|
| `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`, `CLAUDE_CODE_USE_ANTHROPIC_AWS` set to `1`/`true` | the session runs on a cloud provider (commercial terms) | [authentication](https://code.claude.com/docs/en/authentication#authentication-precedence), [data usage](https://code.claude.com/docs/en/data-usage#default-behaviors-by-api-provider) | no | **high**: first in the precedence | value compared with `1`/`true` → `cloud` |
| `claude auth status` → `authMethod` | one of `none`, `claude.ai`, `oauth_token`, `api_key`, `api_key_helper`, `third_party` | [CLI reference](https://code.claude.com/docs/en/cli-reference#cli-commands) | no (status JSON; Tempa keeps only `authMethod`) | **high** for the credential kind; says nothing about the plan | `api_key`, `api_key_helper` → `api_key`; `third_party` → `cloud`; `claude.ai`, `oauth_token` → a subscription login; `none` → `unknown` |
| `ANTHROPIC_AUTH_TOKEN` present | a bearer token for an LLM gateway or proxy | [authentication](https://code.claude.com/docs/en/authentication#authentication-precedence) | the value is; Tempa checks presence only | **medium**: a company gateway in front of the API or a cloud provider; the account behind it is not visible | presence → `api_key` (signal `gateway_token`), only when `claude auth status` gave no answer |
| `ANTHROPIC_API_KEY` present | a Console API key | same | the value is; presence only | **medium**: in an interactive session the developer may have declined the key and use the subscription; `claude auth status` settles it | presence → `api_key`, only when `claude auth status` gave no answer |
| `CLAUDE_CODE_OAUTH_TOKEN` present | a long-lived token from `claude setup-token`; "requires a Pro, Max, Ultra, Team, or Enterprise plan" | same | the value is; presence only | **high** that it is a subscription; the plan is not visible | presence → subscription login |
| Managed settings file `forceLoginOrgUUID` (and `forceLoginMethod`) | claude.ai logins must belong to the listed organisations; Claude Code exits at startup otherwise. The organisation ID is shown "in claude.ai admin settings for Claude for Teams or Enterprise organizations" | [authentication](https://code.claude.com/docs/en/authentication#restrict-login-to-your-organization), [managed settings](https://code.claude.com/docs/en/managed-settings) (paths: macOS `/Library/Application Support/ClaudeCode/managed-settings.json`, Linux and WSL `/etc/claude-code/managed-settings.json`, Windows `C:\Program Files\ClaudeCode\managed-settings.json`) | no (policy, not a credential); Tempa keeps only whether an organisation is pinned and the login method | **medium-high**: enforced by Claude Code for `claude.ai` logins; `claude setup-token` tokens are not checked against it, and someone with admin rights on the laptop can write the file | pinned + `claude.ai` login → `team_or_enterprise`; pinned + `forceLoginMethod: "claudeai"` when `claude auth status` gave no answer → `team_or_enterprise` |
| `/status` in Claude Code (Login method, Organization, Email) | the plan and organisation | [authentication](https://code.claude.com/docs/en/authentication) | contains an e-mail address | n/a | **no**: interactive only, and personal data |
| OTEL standard attributes `organization.id`, `user.account_uuid`, `user.email` | the Anthropic organisation and account of the login | [monitoring](https://code.claude.com/docs/en/monitoring-usage#standard-attributes) | pseudonymous IDs and an e-mail address | low for the plan: every account, personal too, has an organisation | **no** (follow-up below) |
| Hook input (SessionStart and others) | session, transcript, cwd, permission mode, model | [hooks](https://code.claude.com/docs/en/hooks) | no | no account field at all | no |
| `~/.claude.json` account fields, Keychain, `.credentials.json` | the login, its organisation and plan | **not documented** (the credential files hold tokens) | yes / personal data | n/a | **never** |

Caveats, all documented:

- **Environment scrubbing.** Hooks inherit Claude Code's environment, except that `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`
  strips variables and the HIPAA configuration removes Anthropic credentials from the hook's environment
  ([hooks](https://code.claude.com/docs/en/hooks)). Presence checks can then miss an API key; `claude auth status`,
  run from the hook, sees the same scrubbed environment.
- **`claude` on the PATH.** The VS Code extension and the desktop app can run Claude Code without a `claude`
  command on the PATH. Then `claude auth status` gives no answer and Tempa falls back to the environment and
  the managed settings file.
- **MDM and server-managed settings.** Tempa reads only the documented managed settings *file*. A company that
  pins its organisation through an MDM profile, the Windows registry or server-managed settings from the
  claude.ai console is not seen; such logins stay `unknown`.
- **Claude apps gateway.** A gateway sign-in uses the company's cloud provider; `claude auth status` is expected
  to report it as `third_party` (not verified against a gateway deployment).

## Classification

`client/src/account/kind.ts`, pure, first match wins:

1. Not Claude Code (Codex, Copilot, Gemini): `unknown`, signal `other_harness`. Their plans (ChatGPT, Copilot
   Individual or Business, a Google account) have the same consumer/commercial split, but Tempa has no hook for
   them yet and their documented signals were not researched; an adapter adds its own rules.
2. A cloud provider variable set: `cloud` (`cloud_env`).
3. `claude auth status` answered:
   `third_party` → `cloud`; `api_key` → `api_key`; `api_key_helper` → `api_key`; `none` → `unknown`
   (`not_logged_in`); `claude.ai` → `team_or_enterprise` when the managed settings pin an organisation
   (`managed_org`), else `unknown` (`subscription`); `oauth_token` → `unknown` (`subscription`), because
   `claude setup-token` can mint a token in another organisation.
4. No answer from `claude auth status`: `ANTHROPIC_AUTH_TOKEN` → `api_key` (`gateway_token`);
   `ANTHROPIC_API_KEY` → `api_key` (`api_key_env`); `CLAUDE_CODE_OAUTH_TOKEN` → `unknown` (`subscription`);
   managed settings pin an organisation with `forceLoginMethod: "claudeai"` → `team_or_enterprise`
   (`managed_org`); otherwise `unknown` (`no_signal`).

The classifier reads only an allow-listed set of environment variables, and for the three that hold a secret
only whether they are set (a test runs it on an environment that records every key read and fails on any
other). The managed settings reader takes only `forceLoginOrgUUID` (pinned or not) and `forceLoginMethod`.
`claude auth status` is parsed for `authMethod` alone; the rest of its output is dropped unread.

## Consequences for the policy

A tenant that wants only commercial accounts sets `allowed_kinds: [api_key, cloud, team_or_enterprise]`.
Developers on a subscription login then show up as `unknown` and get the guidance; the clean fix for a Team
or Enterprise customer is to pin its organisation with `forceLoginOrgUUID` in the managed settings file, after
which their claude.ai logins report `team_or_enterprise`. Without pinning, Tempa cannot vouch for the account,
and says so instead of guessing.

## Follow-ups

- **Organisation allow-list from OTEL.** Claude Code exports `organization.id` with every metric and event.
  A tenant could list its Team or Enterprise organisation IDs, and a ClickHouse view could count sessions whose
  organisation is not on the list. That uses a pseudonymous ID per session and needs a privacy review first.
- **MDM-delivered managed settings** (macOS configuration profile `com.anthropic.claudecode`, Windows `HKLM`):
  documented, but reading them is platform-specific; add when a customer pins through MDM.
- **A plan signal.** Ask Anthropic to document the plan (or "consumer vs commercial") in `claude auth status`;
  `personal` becomes detectable then.
