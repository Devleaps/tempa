# The first-run checklist

A new tenant's platform owner sees a **Get started** checklist on tempa-web's overview (TEMPA-106,
TEMPA-255): the steps in the order an admin needs them. First Tempa on your own laptop and its first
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

A module with plans adds a sixth step, **Choose a plan** (the cloud module: done when the tenant is on a plan
someone chose, its partner pays for it, or the installation is dedicated to it). Without plans there is none.

Connecting a directory (Entra) is not a step: the installation's operators assign directories. While the
checklist is open and a step is still to do, tempa-web reads it again every 10 seconds, so the first decision
shows up without a reload. While no configuration is live, step 3 says so; the overview then shows no separate
"No configuration published yet" box to platform owners who see the checklist.

The install commands are exactly what `tempa setup` prints (`client/src/setup.ts`, committed for the API as
`api/tempa_api/harness_setup.json`, kept in line by a client test; regenerate with
`TEMPA_WRITE_HARNESSES=1 pnpm --filter @devleaps/tempa test setup`). With the CLI already in a terminal,
`tempa setup --yes` runs them.

**Today's install path is public** (`install_path: public`, TEMPA-110): Claude Code and Copilot install from the
public `Devleaps/tempa-claude-code` and `Devleaps/tempa-copilot`, so the checklist shows no access note. Codex,
Gemini CLI and Antigravity still install from `Devleaps/tempa`, which needs read access to the repository
(`gh auth login`, then `gh auth setup-git`); Get started lists that credential for those three only.

**Hide** puts the checklist away for the whole tenant (stored with who and when, migration 0046, audited as
`tenant.onboarding_change`); "Show the checklist" brings it back. API: `GET` and `PATCH
/v1/tenant/onboarding` (`{"dismissed": true}`), platform owners only; MCP: `get_onboarding` and
`dismiss_onboarding` ([mcp-server.md](mcp-server.md)).
