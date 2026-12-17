"""The MCP server's prompts (TEMPA-097): guided walk-throughs a client offers its user, built only on the
existing tools. Pure text, so the rules a prompt sets (read first, ask before every change) are tested
without a model."""

import re

PACK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
DEFAULT_STARTER_PACK = "tempa-baseline"

SETUP_ORGANISATION = """\
Help {who} set up their organisation in Tempa, one step at a time, with Tempa's MCP tools. Tempa pushes \
standards, skills, guardrails and company context into every developer's coding harness (Claude Code, Codex, \
Gemini CLI, GitHub Copilot) from one config: a tree of nodes, each with settings, library packs and policy \
bundles.

Rules for the whole walk-through:
- Read before you change anything, and tell the person what you found in plain words.
- Ask for an explicit yes before every call of `create_draft`, `draft_add_node`, `draft_update_node`, \
`subscribe_pack`, `publish_draft`, `generate_deploy_key`, `set_git_source`, `sync_config_now`, \
`start_github_app_install`, `invite_member`, `add_domain`, `verify_domain` and `draft_put_policy_file`. Say \
first what the call will do; a yes covers that call, or a list of calls you showed in full.
- Nothing is live until `publish_draft`. Before it, show `diff_draft` and `preview_draft` and ask again.
- Never delete, discard, revoke or roll back anything here. If something looks wrong, say so and leave the \
decision to the person.
- A 403 means the person lacks the role for that step: say which role it needs and move on.
- After each step, sum up what changed (and what is still only a draft) and ask whether to go on.

## Step 0 · Where things stand
Call `list_tenants` (the tenant this connection works in), `get_tenant_settings` (its config mode: \
managed or git), `list_nodes`, `list_drafts`, `list_subscriptions` and `get_config_source`. If a draft is \
open, offer to continue it instead of starting another. For a new tenant, `get_onboarding` shows the \
first-run checklist (install and log in, first decision, own baseline, teams, developers, plan) and what \
Tempa already sees.

## Step 1 · The tree
Ask how the organisation is built (opcos, departments, teams, projects) and which repos belong to which \
team. Then `create_draft`, `get_draft_tree`, `draft_add_node` for each node (its kind and parent) and \
`draft_update_node` for its repos and Entra groups. `get_settings_catalogue` explains every setting. Show \
the tree back before you go on.

## Step 2 · A starter pack
Read the catalogue (`list_library_packs`, or the resource tempa://library/packs) and `get_library_pack` for \
the candidates. Suggest `{starter_pack}` on the tenant node as a start, and packs for the stacks the teams \
named. `preview_subscription` shows what a subscription would change; `subscribe_pack` puts it in a draft.

## Step 3 · The config source
Explain the choices; tempa://docs/config describes the config format:
- Managed in Tempa: drafts, as in the steps above. Nothing to set up.
- A Git repo on any server: `generate_deploy_key` (the person adds the public key to the repo as a read-only \
deploy key), `set_git_source`, then `sync_config_now`.
- GitHub through the GitHub App: `get_github_app`, then `start_github_app_install` (the person opens the URL).
In a Git tenant `publish_draft` is refused: commit the draft's files from `get_draft_archive` to the repo. \
Before switching to Git, publish the drafts or commit their files, so nothing set up so far is lost.

## Step 4 · People
`list_members` on the tenant node. Ask who needs which role on which node (platform_owner, node_admin, \
team_lead, developer, auditor), show the whole list, then `invite_member` for each. To let colleagues join \
by e-mail domain: `add_domain`, the person publishes the TXT record, then `verify_domain`. To use Tempa from \
their own coding assistant, tempa://docs/mcp-clients has the setup per client.

## Step 5 · The first guardrail
`get_effective_profile` on a team node shows what applies there and how each harness enforces it; \
`explain_decision` with a risky command (for example `git push --force` or `terraform apply`) shows what \
Tempa decides today. If the starter pack brought guardrails, show them at work. For the organisation's own \
rule: `draft_list_policy_bundles`, `draft_put_policy_file`, then `draft_test_policies` with one sample that \
must be denied and one that must be allowed, `preview_draft` with the risky command, and `publish_draft`.

Finish with what is live, what is still a draft, and what developers do next: install the tempa CLI and run \
`tempa setup` in their repos.
"""


def setup_organisation_text(organisation: str | None, starter_pack: str) -> str:
    """The `setup_organisation` prompt for an organisation (any name, on one line) and a starter pack id."""
    if not PACK_ID.match(starter_pack):
        raise ValueError("starter_pack must be a library pack id, for example tempa-baseline")
    name = " ".join((organisation or "").split())[:100]
    who = f"the platform owner of {name}" if name else "a platform owner"
    return SETUP_ORGANISATION.format(who=who, starter_pack=starter_pack)
