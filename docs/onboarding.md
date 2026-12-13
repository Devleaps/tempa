# Tempa onboarding: for developers

Tempa gives every Devleaps developer the same standards, workflows, guardrails and company context inside
their own Claude Code, from one place. Your coding traffic stays in your own subscription; Tempa only
configures your harness and checks risky actions.

It takes about two minutes.

## 1. Install

You need Claude Code, Node 20 or newer (`node --version`) and GitHub access to `Devleaps/tempa-claude-code`
(the plugin's own repository, TEMPA-171). If Node is missing: `brew install node` on macOS, or your
distribution's `nodejs` package on Linux. The plugin carries the Tempa CLI, so there is nothing else to install.

```sh
gh auth login && gh auth setup-git           # once, if git cannot read private Devleaps repos yet
claude plugin marketplace add Devleaps/tempa-claude-code
claude plugin install tempa@devleaps        # or /plugin install tempa@devleaps inside Claude Code
```

Details and troubleshooting: [install.md](install.md).

## 2. Log in

In Claude Code:

```text
/tempa:login
```

Claude shows you a code and your browser opens on `https://tempa.devleaps.nl/device`; confirm the code,
sign in with your Devleaps account and choose **Connect this device**. That is it: the next Claude Code
session picks up your profile.

If your profile has an MCP server you sign in to yourself (the second brain, Atlas), the same page shows
**Also connect Atlas**, ticked: your browser goes on to Atlas's consent ("Allow Tempa to read Atlas?"; you are
usually signed in to Microsoft already) and ends on **All set**. Your coding agent then sees exactly what you
may read in Atlas, nothing more. Skipped it? Connect later in Tempa under **Me**, **MCP servers**, or follow the
link your agent shows when it first needs Atlas ([auth.md](auth.md#signing-in-to-mcp-servers-yourself-tempa-283)).

Want `tempa status` and `tempa doctor` in your terminal too? Run `/tempa:install-cli` once.

## 3. What changes for you

**Every session starts with your team's setup.** When Claude Code starts in a repo, Tempa fetches the profile
for that repo (the repo decides, not you: a client repo gets that client's setup) and puts it in place:

| You get | Where it shows up |
|---------|-------------------|
| Coding standards | `.claude/rules/tempa-*.md`, loaded by Claude Code |
| Workflows and skills (TDD, bug fix, PR description, ...) | `.claude/skills/tempa-*`, available as skills |
| Commands and subagents | `.claude/commands/tempa-*`, `.claude/agents/tempa-*` |
| Company context (the second brain) | one MCP server, `tempa`, in every session |
| Guardrails | checked before risky tool calls |

**Nothing ends up in git.** Tempa lists every file it writes in `.git/info/exclude`, which is local to your
clone. It never touches `.gitignore` or committed files, so client repos stay clean.

**Guardrails, not a cage.** Before a shell command or another risky action runs, Tempa checks it against the
policies for the repo:

- most everyday commands just run;
- some ask you first (for example `git push --force` or an unknown command, depending on your team);
- a few are denied with a reason, for example `pip install` in a uv project or `terraform apply` from a
  laptop; the reason tells Claude what to do instead;
- after an edit, Tempa may add a hint for Claude (for example about comment style).

Read-only tools (reading, searching) are never slowed down.

**Offline is fine.** On a train Tempa uses the last profile it fetched. With no cached profile at all, the
first risky action asks you once and the rest of the session continues.

**Telemetry is about the team, not you.** Claude Code sends usage telemetry (sessions, tokens, tool
decisions) to Tempa. It is pseudonymised on arrival, prompt and code content are not stored, and dashboards
show team-level numbers only. Nobody ranks individual developers with it.

## 4. Feedback

You are in the pilot: tell us what gets in your way.

- **Slack:** post in `#tempa-pilot` (a guardrail that blocked you wrongly, a standard that is off, a skill
  you miss). Paste the reason Tempa gave.
- **A champion skill or workflow of your own?** Propose it as a pull request on
  your config repo under `skills/`; your team lead approves it and it reaches everyone in
  your team at their next session.
- **Something broken?** Ask Claude to run `tempa-launch doctor` (or run `tempa doctor` in a terminal) and
  include its output.

## For platform owners: the first-run checklist

A new tenant's platform owner sees a **Get started** checklist on tempa-web's overview (TEMPA-106,
TEMPA-255): six steps in the order an admin needs them. First Tempa on your own laptop and its first
decision: about ten minutes, nobody else needed, and the baseline from setup is live already. Then the team.
Each step is ticked from what Tempa really sees; nothing about the progress is stored. Each step links to the
page where it is done.

| Step | What to do | Done when |
|------|------------|-----------|
| 1. Install Tempa and log in on your laptop | the install commands per harness (below), then `/tempa:login` in Claude Code, or `tempa login --endpoint <this installation> --tenant <your tenant>` | a logged-in device of the tenant (not revoked) reported the harness it runs in (its heartbeat) |
| 2. See your first decision | open a repo and let the agent run a shell command | `POST /v1/decide`, which only a device token can call, answered a call of the tenant (the decide tally) |
| 3. Make the baseline your own | add a starter pack in the Library, add a standard in a draft and publish it, or connect a Git repo | a config version is published beyond the tenant's initial setup (the installation's default packs) |
| 4. Add your teams | **Add a team** on the Tree page, with its repos | the tree has a node below the tenant node |
| 5. Invite your developers | invite them on People, or let people at your verified e-mail domain join | an invite was sent (and not revoked), a verified domain lets people join or ask to, or a second person was admitted |
| 6. Choose a plan | compare the plans and subscribe under Settings, Plan and billing | the tenant is on a plan someone chose (billing, an operator or its partner), its partner pays for it, or the installation is dedicated to it |

Connecting a directory (Entra) is not a step: Devleaps operators assign directories today. While the checklist
is open and a step is still to do, tempa-web reads it again every 10 seconds, so the first decision shows up
without a reload. While no configuration is live, step 3 says so; the overview then shows no separate "No
configuration published yet" box to platform owners who see the checklist.

The install commands are exactly what `tempa setup` prints (`client/src/setup.ts`, committed for the API as
`api/tempa_api/harness_setup.json`, kept in line by a client test; regenerate with
`TEMPA_WRITE_HARNESSES=1 pnpm --filter @devleaps/tempa test setup`). With the CLI already in a terminal,
`tempa setup --yes` runs them.

**Today's install path is public** (`install_path: public`, TEMPA-110): Claude Code and Copilot install from the
public `Devleaps/tempa-claude-code` and `Devleaps/tempa-copilot`, so the checklist shows no access note. Codex,
Gemini CLI and Antigravity still install from `Devleaps/tempa`, which needs read access to the repository
(`gh auth login`, then `gh auth setup-git`); Get started lists that credential for those three only. Before
TEMPA-110 the value was `private-plugin-repos`, and the checklist asked to arrange access with Devleaps.

**Hide** puts the checklist away for the whole tenant (stored with who and when, migration 0046, audited as
`tenant.onboarding_change`); "Show the checklist" brings it back. API: `GET` and `PATCH
/v1/tenant/onboarding` (`{"dismissed": true}`), platform owners only; MCP: `get_onboarding` and
`dismiss_onboarding` ([mcp-server.md](mcp-server.md)).

## Turning it off

`tempa logout` (or ask Claude to run `tempa-launch logout`) removes your login and Tempa's telemetry
settings; `claude plugin disable tempa` switches the plugin off. Tell us in `#tempa-pilot` why, so we can fix
it.
