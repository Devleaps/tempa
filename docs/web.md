# tempa-web

The admin web app: the tree, every node's (or developer's) effective profile with the why, the people on a
node, the audit log, the KPI dashboard, the fleet and the config versions. Config changes are pull requests
on the config repo (git tenants) or drafts published here (managed tenants, TEMPA-084), and every node and
asset view links to its file in the repo; who has which role can also be
managed here (People, TEMPA-064).

Next.js 15 (App Router), React 19, Tailwind 4, Tempa's design tokens ([design-system](design-system/README.md)). Every page is a server
component that calls tempa-api server-side with the signed-in person's token; the browser never sees a
token or the API's address. Interactive views (People) are client components that read and write with
TanStack Query through the [BFF proxy](#bff-proxy), starting from the state the server rendered.

## Pages

| Path | Who (roles on some node) | What |
|------|--------------------------|------|
| `/` | everyone signed in | the **Overview**, or your landing page ([Landing page per role](#landing-page-per-role-tempa-289)): a developer, an auditor of the whole tenant, an operator, or a viewer whose only page is a module's, with no other role is sent on from `/`, and gets the Overview from the menu at `/?view=overview`. For an admin role: your roles, scope, live config, links to the sections you have, each with a line on what it is for (a module's admin pages, and the Operator console for an operator, too); for the tenant's platform owners the first-run checklist on top (TEMPA-106, TEMPA-255, [onboarding.md](onboarding.md)): six steps, your own laptop and first decision first, each linking to where it is done, re-read every 10 seconds while open and not complete; it holds the "No configuration published yet" next steps, which others still see as a box. The Default team card says where the default team comes from: Entra groups only for an Entra sign-in, else the first team the person got a role on. Below it, **what needs your attention** (TEMPA-276, `GET /v1/overview`, counted on the server in your scope, [auth.md](auth.md#the-overview-per-role-tempa-276)): for team leads, node admins and platform owners the enrolled share, active developers this week and the deny rate of the last 7 days against the 7 before (each opening the dashboard on the same days), and the stale and behind devices (opening Fleet filtered on them; "to revoke" for whoever may revoke); for node admins and platform owners the pending join requests (opening People); for auditors and platform owners the audit entries of the last 7 days by area and the chain check of their range (opening the audit log on those days and actions); for auditors and platform owners of the whole tenant **Evidence readiness** (TEMPA-288): how many of the evidence report's sections a report made now could fill and why not the others, the audit chain of the last 7 days and when the report was last made and by whom (opening the report). Every tile's number is the number of rows on the page it opens. For a developer (TEMPA-277): **Your setup**, three checks from `GET /v1/me/devices` (enrolled: how many devices are logged in; config in sync: devices behind; CLI up to date: a required or available update) and the one next step, the most pressing first: install and log in (to Get started), update Tempa when the organisation requires it (the harness's update command), `tempa sync` when a device runs an older config, start a session when no device reported yet, an available update, or "You are set up"; then their work board. Without a sign-in, `/` goes to `/login`, or is the public home page when a module brings one ([The public home page](#the-public-home-page-tempa-101)) |
| `/me[?repo=<git remote>]` | everyone signed in, developers included (**My profile**, first in the Me group) | what your own coding agent gets from Tempa in a repo, and why (TEMPA-258, `GET /v1/me/profile`): the same effective profile your CLI gets, with the level of the tree that set every item, its mode, the chain per item, the source of every rule and the coverage per harness (the components of the node page). **Repo** takes a git remote (recent ones offered); a line says how it picked your team (the repo belongs to it, your default team, or the organisation's default). **Explain** replays a command or a tool call against that profile (`POST /v1/me/explain`). **My latest decisions**: your newest denies and asks with why, in words, and a link to My decisions. Only your own: there is no way to view someone else's here |
| `/me/devices` | everyone signed in (**My devices** in the Me group) | the computers you logged in with `tempa login` in this tenant, one row each with its active logins beneath it ([auth.md](auth.md#devices-and-logins)), the ones without an active login under **Inactive**, collapsed (TEMPA-277, `GET /v1/me/devices`): name and OS, harness and its version, CLI version with **Update available** or **Update required**, config **In sync**, **Behind** or **Not reported yet**, last seen (with **stale** after the fleet's stale period), each with **Revoke** (confirmed; `POST /v1/me/devices/{id}/revoke`, all its logins end at once and it runs `tempa login` again). Only your own devices; without any, a link to Get started |
| `/me/decisions` | everyone signed in (**My decisions** in the Me group) | your own recent denies and asks from Tempa's policies, the last 30 days (TEMPA-278, part of TEMPA-259; `GET /v1/me/decisions`): when, tool and harness, decision, why in words with the policy ids it came from (TEMPA-258; derived from the policy ids, as the log keeps no message) and team. A decision an exception could waive has **Ask for an exception**: a dialog with why the call is legitimate and, optionally, the command to allow (one plain command, exact or `:*`), with a warning never to include a secret (`POST /v1/exception-requests`); one already asked shows its status. Below, **My exception requests**: status (waiting for an approver, draft made, declined, withdrawn), an approver's reason, the draft's state, and **Withdraw** for an open one (confirmed). Only your own; the decision log keeps no command |
| `/me/notifications` | everyone signed in (**Notifications** in the Me group) | which e-mails Tempa sends you in this tenant (TEMPA-279, `GET` and `PUT /v1/me/notifications`): one switch per kind (a draft awaits your approval, your draft was approved, published or discarded, an exception request awaits you, your exception request was decided, a join request waits, the weekly team digest, fleet alerts), each saying whether it follows the default for your roles or your own choice, with **Back to the default**; a kind your roles do not get is shown switched off. With the weekly digest, its **Day** (Europe/Amsterdam). When the installation sends no mail, a notice says so and the choices are kept for when it does. Who gets which mail: [operations.md](operations.md#notifications-migration-0060-tempa-279) |
| `/guardrails/exceptions` | `config.approve`: platform owners, node admins, team leads, standards owners (**Guardrails** under What agents get, with the number of open requests as a badge) | the exception requests from developers on nodes where you approve config (TEMPA-278, `GET /v1/exception-requests`): who, team, the decision, the reason and the proposed command, with **Make a draft** (node through the NodePicker, limited to where you approve; the command; the policies it waives) that starts a config draft with a `policy_exceptions` entry linked to the request, and **Decline** with a reason the requester sees. **Show decided requests too** lists the closed ones with their draft or reason |
| `/get-started` | everyone signed in (**Get started** in the Me group) | per harness: what you need, the install and login commands with a copy button each, how to check it works |
| `/home` | public | only when a module brings it (the cloud module: Devleaps' own site, with its packages and prices); the core has no public home page ([The public home page](#the-public-home-page-tempa-101)) |
| `/teams` | `tree.read`: every admin role | tenant, opcos, departments, teams, projects and their repos; filter by node or repo; per node the people whose default team is in its subtree, their devices and the enrolled share (counted by tempa-api, where the viewer has `kpi.read`), with links to People, Devices and Insights filtered to it where the viewer may open them; each node links to its file in the tenant's own config repo (none for a managed tenant, whose config is edited in drafts; the installation's `TEMPA_WEB_CONFIG_REPO_URL` only for the home tenant without a source of its own); for platform owners **Add a team** under a tenant, opco or department opens the open draft (or a new one) on its Tree tab with the add panel; "No configuration published yet" with the next step while the tenant has no live version |
| `/teams/<id>` without a live config | `profile.read` | "No configuration published yet" instead of tempa-api's 503: for platform owners **Start a draft** and **Connect a Git repo**, a neutral line for everyone else |
| `/teams/<id>[?user=<email>]` | `profile.read`: every admin role | the node, its repos and its effective profile (or a person's on it): standards, skills, commands, subagents, policies, MCP endpoints, permissions, settings, each with the node that set it, its mode and config version, and **How it got here**: every level on the path that added, removed, overrode or locked it, with its mode; per section the items removed on the way down; every allow, ask and deny rule with the node that set it; expand an asset's content; link to its file (none for a managed tenant); **View as** picks one of the node's people (a role on the node or above, within the viewer's part of the tree, or the node as their default team; `member.read`), with a note when the node is not their default team; **Explain** gives the live decision for a shell command or a tool with its input, optionally as one of those people, with how it comes about; a "People" button when the viewer may read the node's members |
| `/people?node=<id>` | `member.read`: team lead, auditor, node admin, platform owner | the people with a role on the node (each role with its source: config repo, Tempa or demo; "Manage"/"Details" opens a dialog per person with what each source means and revoke for roles granted in Tempa), **Add someone** (invite an e-mail address, or grant the role now to someone who has signed in before; only the roles the viewer may hand out are offered), pending invites with withdraw. Without a mail transport the new invite's link is shown once in a dialog to copy and share ([auth.md](auth.md#managing-roles-in-tempa)). For viewers with `member.write`, **Join requests** on top: people who signed in with a verified address at one of the tenant's domains and ask to join, with **Approve** (developer on the request's node) and **Deny** (confirmed in a dialog); only the requests on nodes where the viewer may hand out developer ([auth.md](auth.md#verified-domains-and-joining-by-e-mail-domain)) |
| `/invite` | anyone signed in | accept an invite: see [Invites](#invites) |
| `/choose-tenant` | anyone signed in | which of their tenants to work in, after a sign-in without a tenant of its own by someone in several (TEMPA-113, [Several tenants](#several-tenants)) |
| `/insights?node=&from=&to=&harness=` (**Adoption and decisions**) | `kpi.read`: team lead, auditor, node admin, platform owner | enrolment and who is on the live config, active use, policy decisions per policy, use per harness; the work board's period presets, every rate over the period compared with the previous period, sortable tables with a CSV each, teams linking to their node, Devices and Work, decision counts opening the work board for that team, policy and period ([kpis.md](kpis.md#tempa-web)); tables plus small visuals; team grain only |
| `/evidence/audit?action=&actor=&target=&node=&from=&to=&before=` | `audit.read`: auditor, node admin, platform owner | the audit log with filters and paging (50 per page, "Older entries" pages with `before`). **Actions** are checkboxes grouped by area (config, people, devices and connections, tenant, partner, operator) with readable names; any number of them (`action` repeats). **Actor** suggests the people and services that acted in the viewer's scope; date presets (today, this week, the last 7 or 30 days) as on the work board. The card says how many entries match on every page (counted on the server) and whether the hash chain holds for the entries shown, or at which entry it broke. Details show as labelled fields per action, the raw JSON and the hash behind a disclosure; clicking an actor, target or node filters on it. **Export** downloads the entries that match, in the viewer's scope, as CSV or JSON (`/api/audit/entries`, recorded in the log); platform owners also download the tenant's whole chain as JSONL or CSV (`/api/audit/export`); platform owners and auditors of the whole tenant open the evidence report from here or from the Evidence group (the evidence module's documentation) |
| `/insights/work?node=&from=&to=&view=list\|kanban&policy=` (**Work**) | everyone: `work.read` (team lead, node admin, platform owner) sees their part of the tree, a developer their own work | the live work board: **list** (the default) shows the sessions working now grouped by step; **kanban** shows every work item in progress or delivered in the period as a card in its step's column ([work-board.md](work-board.md#views)); below both, what was delivered, with a CSV; `policy` narrows the board and the delivered list to the work where that Tempa policy decided (the dashboard's drill-down) |
| `/insights/work/item?key=&node=&only=notable` | as `/insights/work` | the log of one work item: summary, sessions and a timeline of what happened, all events or the notable ones ([work-board.md](work-board.md#the-work-item-log)) |
| `/pricing` | public | only when a module brings it (TEMPA-102); the core has none, and no page links it then (`PRICING_PUBLIC`) |
| `/why`, `/why/<page>` | public | the positioning pages (TEMPA-103, [Positioning pages](#positioning-pages-tempa-103)): one control plane for every harness, then `vendor-settings` (next to the vendors' own settings, with a comparison table), `engineering-leads`, `platform-teams`, `security` and `eu`; an unknown page is a 404 |
| `/docs`, `/docs/<page>` | public | the public docs (TEMPA-104, [Public docs](#public-docs-tempa-104)): an index per group and each allowlisted file of `docs/` rendered, with the docs navigation and "On this page"; any other name is a 404 |
| `/contact[?kind=demo\|enterprise\|question]` | public | contact and demo requests (TEMPA-109, [Contact requests](#contact-requests-tempa-109)): the form while a module files requests, else the contact link; after a submit a thank-you or what went wrong |
| `/security` | public | the trust page (TEMPA-107, [Trust pages](#trust-pages-tempa-107)): the security measures in place and `SECURITY.md` |
| `/sub-processors`, `/legal` | public | only when a module brings them (TEMPA-107, [Trust pages](#trust-pages-tempa-107)): a hosted service's sub-processors and the status of its terms, privacy policy and DPA; the core has none, and no page links them then |
| `/robots.txt`, `/sitemap.xml` | public | for search engines: the public pages of the production host only ([Domain and naming](#domain-and-naming-tempa-100), TEMPA-100) |
| `/devices[?node=<id>][&filter=stale\|behind]` (**Devices**) | `device.read`: team lead, node admin, platform owner | one row per device with its active logins beneath it ([auth.md](auth.md#devices-and-logins)), devices without one under **Inactive** (collapsed, open with a `filter`); versions, last seen, stale, update available, behind the config they should run; `node` narrows it to owners whose default team is in that subtree, `filter` to the stale devices or the ones behind (filtered on the server; the overview's tiles link here) |
| `/config` | `config.read`: every admin role | **Changes** in the menu (the URLs stay `/config`): the **Overview** tab (TEMPA-270). Config is a set of pages with a tab bar (`web/src/lib/config-pages.ts`, a `nav` of links with `aria-current="page"`): **Overview**, **Drafts and approvals** (`/config/drafts`), **Versions** (`/config/versions`), **Rollout and safety** (`/config/rollout`) and **Source and publishing** (`/config/source`). Every tab, and the Library, opens with **How this works**: two or three sentences on what the page is, how it works in the tenant's mode (Git or managed; a managed tenant never reads Git-only wording) and what the viewer's roles let them do there, with a link to the public doc; it collapses, and stays collapsed in that browser (`localStorage`, `tempa.collapsed.<page>`; without storage it simply starts open). The overview shows the live version and the open drafts, where the config lives (a link to the tenant's own repo), what each tab is for, and the modes (locked, extendable, open) with what each means; "No configuration published yet" with the next steps while nothing is live. Old links to the one-page Config still work: in the browser `#edit`, `#versions`, `#source`, `#packs`, `#kill-list`, `#plan`, `#billing`, `#login-policy` and `#domains` go to the page that holds that part now, keeping the query (`?billing=success`) |
| `/config/versions` | `config.read`: every admin role | the config versions, the last 100 newest first: the version (opens it), **Source** (Git sync, Draft with the draft's title, Library pack, Upload, Import from Git; "rolled back to" when a rollback made it live again), **Published by**, status, validated, published and issues, with a legend of the statuses (live, valid, superseded, invalid, pending). Only a Git sync links its commit, and only into the tenant's own GitHub repo (and the overlay's); a managed tenant's versions have no Git links at all. A version opens in a dialog (TEMPA-271, deep link `?version=<id>`): status, source (with the pack, kind and version for a pack's draft), published by, a link to the draft it came from, the commit or reference, the rollback to it, its times, the validator's issues and its files; a file opens read-only below the list (`&file=<path>`; a binary file shows no text). **Compare** two versions with the form above the list, or from an opened version (**Compare with the version before**, **Compare with live**): a dialog (`?compare=<id>&against=previous\|live\|<id>`) with the summary, what changes in nodes, settings, assets and packs (only the files when a version did not validate) and a unified diff per file, rendered as a draft's diff. All of it loads on the server (`GET /v1/config/versions/{ref}`, `.../files`, `.../files/{path}`, `.../diff`); nothing goes through the browser proxy. Without versions, what makes the first one (a commit on the repository's branch, or a published draft) |
| `/config/source` | `config.read`; the source and settings for platform owners of the whole tenant | **Source and publishing**. Others read where the config lives. Platform owners of the whole tenant get the **Config source** (`#source`, TEMPA-081, [config.md](config.md#webhooks-and-the-sync-history-tempa-081)): the repository with **Connect a repository**, **Change** and **Disconnect** (confirmed) (TEMPA-210, [config.md](config.md#git-sources-any-git-url-tempa-079): a dialog with type, URL, branch, folder, catch-up interval and credentials, none for a public https repo, a deploy key generated there with its public key to copy and where each host takes it, or a write-only token; a plain message when the secret store is off; **Test the connection** reads the branch head with what the form holds and saves nothing, showing the head and a first-seen SSH host key to compare, or why it failed and what to fix (TEMPA-272); tempa-api's errors in the dialog; a managed tenant stays managed), its deploy key, the pinned SSH host keys with **Reset the pinned host keys** (confirmed, TEMPA-272), the last syncs with who started them, outcome and result or error (refreshing while one runs), **Sync now**, and the push webhook: its URL, the branches that sync, whether the secret is set, **Generate the secret** (shown once) and where each Git host takes it, and, when the installation configured it, the **GitHub App** (TEMPA-080: **Install the GitHub App**, the installation it is bound to, **Forget this installation**, and the outcome of the install GitHub sent back; its setup callback returns here), and the **Source of truth** (TEMPA-090, [config.md](config.md#switching-the-source-of-truth-tempa-090): the mode, **Download live as a zip** (`/api/config/export`), **Preview the export** then **Push live to a new branch** with a link to open the pull request, **Preview the import** then **Import and switch to managed**, **Preview switching to …** then **Switch**, the dry runs showing the files that differ; every change confirmed); then the **Publishing settings** (TEMPA-272, [config.md](config.md#tenant-settings)): publish approvals (on or off, per draft and per kind of node), pull requests from Tempa (Git tenants only: on or off and the branch prefix) and the MCP endpoint urls (an endpoint name and an https url per row), each with where its value comes from (set for the organisation, set by the installation's operator, or the default). **Edit** opens a form; **Save** asks for confirmation with what the change does (recorded in the audit log), and tempa-api's refusal shows as its message in the dialog. A key tempa-api does not list as `editable` stays read-only. The Connect dialog and the Source of truth panel are there before a repository is connected too |
| `/catalogue/library` | `config.read`: every admin role (**Standards and skills** in the menu) | the starter library (TEMPA-121, [library.md](library.md#the-library-in-tempa-web-tempa-121)): a card per pack the tenant may see (name, description, publisher: **Tempa**, **from <partner>** or **Yours**, a **private** mark, the latest version, the kinds of assets inside, a **subscribed** badge with pin and node); **Search** (name, description, asset names) and filters (publisher, kind, subscribed). A card opens the pack in a dialog: the tenant's subscription (status, pin, node, a link to the draft to review or the open update proposal, **Propose <version> now**, **Unsubscribe** confirmed), the versions newest first with their changes and yanked ones marked with the reason (**Show** a version's contents), the contents per kind (standards, skills, commands, agents, policy bundles, MCP templates with their URL and placeholders), each file a read-only preview (Markdown rendered with the asset editors' renderer, frontmatter apart; Rego and YAML as monospace), and the settings the pack suggests. Config editors of the whole tenant **Add to a node**: a dialog with the node tree, the version (latest or a pinned one), **Also take the pack's default settings**, a form per MCP template (every placeholder, required when the adopted defaults use the template, checked as you type) and **What changes** (the node's settings before and after, which defaults are adopted, templates left out; from `POST /v1/library/subscriptions/preview`); **Make the draft** lands on the draft (diff, preview, publish; in git mode its zip). Below the packs, **Subscriptions** (`#subscriptions`, the one place they are managed; `/config#packs` comes here, TEMPA-118): the pack subscriptions with node, pinned version, status, a warning for a yanked pin and a link to the draft to review; for config editors **Subscribe** (a pack and a node, optionally the pack's default settings: it opens the draft), **Unsubscribe** (confirmed) and **Look for updates** ([library.md](library.md#subscriptions-tempa-118)); a pack of the partner that manages the tenant is labelled **from <partner>** (TEMPA-169) |
| `/config/rollout` | `config.read`: every admin role | staged rollouts and kill switches (TEMPA-091, [config.md](config.md#staged-rollout-and-kill-switches-tempa-091)): per node (within the viewer's scope) which version it gets and why (live, canary, kill switch: last good or minimal); the staged rollout with **Promote to every node** and **Abort** (an optional reason) for platform owners; the engaged kill switches with **Release**, and **Engage** (where: the tenant or a node, last good version or minimal profile, a reason) for platform owners and node admins in their subtree; every action confirmed. A draft's publish dialog offers **Stage on these nodes first**. Then **Withdrawn assets** (`#withdrawn`, the kill list): assets taken out of every profile at the next sync whatever the config says, with asset, reason, by and when, and a line on how a kill switch differs (it falls a node back to an earlier or minimal profile) |
| `/config/drafts` | `config.read`: every admin role | the tenant's config drafts (TEMPA-084, [config.md](config.md#drafts-change-the-config-in-tempa)): title, status, base (and whether it is behind live), errors, last change; also published and discarded ones on request; in git mode the reason a draft cannot be published here. Platform owners of the whole tenant (`config.edit`) **New draft** from the live version (a tenant that never published starts from its `tenant.yaml`), or **Upload package** (TEMPA-082, [config.md](config.md#upload-a-config-package-tempa-082)): pick a .zip or .tar.gz of the whole config tree (checked for its name and the 50 MiB limit first), see the upload's progress, then land on the new draft (its title the one typed above, else `Upload <file>`); a refused package shows tempa-api's reason. Upload drafts show `uploaded <file>`. Standards owners on the tenant node (`config.edit_content`, TEMPA-280) have **New draft** too, not **Upload package**. A legend explains the statuses (open, published, discarded, valid, errors, behind live) |
| `/config/drafts/<id>` | `config.read` | one draft: its state (revision, base, mode, whether it can be published and why not; for an upload the package's file name, format, size, stripped folder and hash; for a pack subscription or update proposal the pack and version, and its description with the changelog; in git mode a **Download its tree as a zip** link, `/api/config/drafts/<id>/archive`, and with pull requests from Tempa on (TEMPA-089, [config.md](config.md#pull-requests-from-drafts-tempa-089)) **Open a pull request** for platform owners, then the branch with a link to the pull request or to the host's page to open it) and the validator's issues. When Publish is off, the reason stands beside the button (tied to it with `aria-describedby`). Six tabs (`?tab=` opens one): **Tree** (the default, TEMPA-085, [config.md](config.md#editing-the-tree-in-the-ui-tempa-085)): the node tree with kind icons, expand and collapse, repos and error counts per node, node files that do not load, **Add a node**, **Diff against live**; a node opens a dialog with its issues, **Name**, **Repos** (one per line, git remotes normalised), **Entra group bindings** (group object id, role, default team), and every setting from the settings catalogue: what the node sets, what the levels above set and what their mode lets this node do, and (when the draft is valid) the effective value with where each part comes from, from the draft's preview; **Set here**/**Change** opens the setting's editor (a mode picker and, per shape, the assets to add and the ones above to remove, allow/ask/deny rules, a toggle, a choice, a duration or JSON), **Remove here** unsets it (confirmed); **Add a node below**, **Move** (only where the kind order allows), **Preview this node** and **Delete** (confirmed; a node with children or repos needs "also delete its subtree") each in the dialog. Every change is one operation tempa-api writes as YAML and validates; read-only for viewers without `config.edit`. **Assets** (TEMPA-086, [config.md](config.md#editing-assets-in-the-ui-tempa-086)): the standards, skills, commands, subagents and MCP endpoints per kind with their description, which nodes add or remove each one, extra files, the library pack an asset comes from (read-only) and error counts, **New** per kind; an asset opens its editor: path, who uses it and its issues, the frontmatter as a small form (description, other text fields; non-text fields are kept and named) above the Markdown body with a live preview (rendered as elements, never as raw HTML; links only to http(s), mailto and relative targets), a skill's other files (open, change, **Add a file**, **Remove**, confirmed in a dialog), or the MCP endpoint form (URL, auth, every tool or an allowlist, description); **Add to a node** (sets the kind's list setting on a chosen node with the tree's `set_setting`, keeping its mode), **Rename** (the nodes that name it follow) and **Delete** (an asset in use needs "also take it out of the node settings") in dialogs. **Policies** (TEMPA-087, [policies.md](policies.md#writing-and-testing-policies-in-the-ui-tempa-087)): the policy bundles (the config's own first, then library packs' with a pack badge, read-only) with their rule files, unit tests and samples, which nodes use each one and error and warning counts, **New**; a bundle opens with its files as tabs and an editor per file (monospace, line numbers, the validator's errors and warnings marked on their lines with the message as the line's title, **Save**, **Undo changes**, **Delete file**), **New file** (a unit test or `samples.yaml` start from an example), **Rename** (its package and the nodes that name it follow) and **Delete** (a bundle in use needs "also take it out of the node settings") in dialogs; a **Test** panel (the bundle's, or every bundle's, Rego unit tests through `opa test` and its sample events on a node, the draft next to live: expected, both decisions with reason, guidance and policy ids, passed/failed with why, "differs from live"; **Try** a shell command with what it should get, then **Keep in samples.yaml**); and an **Explain** panel (a shell command, or any tool with its input as JSON, on a node: the decision on the draft and on live with how it comes about: the tool kind, which part of the engine decides, each bundle on its own, each command of the line). The test and explain panels work for readers too. **Files**: the files with a plain text editor for one file at a time (**Save** validates at once and sends the revision, so a change on top of someone else's is refused; **Add** a new path; **Remove**, confirmed). **Diff against live** (loads when the tab opens; the Tree tab's **Diff against live** opens it too) (what changes in nodes, settings and assets, then per file a coloured unified diff). **Preview** (the Tree dialog's **Preview this node** opens it): a node from the draft's tree (also one new in the draft), optionally as a user, optionally with a Bash command to explain, showing the effective profile with the draft next to live per item kind (added and removed items marked) and the decision on both; **Rebase onto live** when the base moved, **Publish** (`config.publish`, confirmed; managed tenants) and **Discard** (confirmed); when the tenant asks for approvals (TEMPA-088, [config.md](config.md#approvals-tempa-088)) the state says how many the draft has of how many from which node, and who approved, with **Approve revision N** for someone with `config.approve` there who did not change the draft and **Withdraw my approval** for an approver. Standards owners on the tenant node (`config.edit_content`, TEMPA-280) open a draft on its **Assets** tab and change standards, skills, commands and subagents there (**New**, the editor, and **Rename** and **Delete** of an asset no node names); MCP endpoints, **Add to a node**, renaming or deleting an asset a node names, and the Tree, Policies and Files tabs stay read-only for them. They see **Rebase onto live**, **Discard** only on a draft they started, no **Publish**, and no **Approve** on a draft they changed |
| `/operator` | the installation's operators (`operator` in `/v1/me`) | the operator console (TEMPA-057): the tenants with status badge, plan, partner, who pays, whether the tenant's own platform owner joined (TEMPA-253), counts, live config and 429s; a search on name or id, filters on status, kind, partner and (with billing) payer, and an order, all applied by tempa-api, with **Previous** / **Next** pages of 25 and the server's count; **New tenant** (with the plan, an optional partner and, with billing and a partner, who pays; the tenant's page opens next, after the invite link when no mail was sent), **Suspend** (with a reason), **Reactivate**, **Export** (a confirmation naming what the file holds, then the download), **Delete** (suspended tenants only, typed confirmation), each in a dialog; pending telemetry deletions with **Retry all**; a search box on every operator page ([operations.md](operations.md#operator-console-tempa-057)) |
| `/operator/tenants/<id>` | operators | one tenant: facts, config sync on this replica, lifecycle actions, the **operator settings** editor (Entra directories, rate limits), a module's cards (its `operatorTenant` slot, [modules.md](modules.md#slots-in-the-cores-pages)), **Admin consent** (TEMPA-061: a read-only admin consent link per assigned Entra directory, and one built for any directory id typed in, to send a customer's global admin; [auth.md](auth.md#admin-consent-for-customer-directories)) and the read-only **support view** (tree with each node's effective profile in a dialog, config versions, fleet summary, recent audit), loaded only on request because each opening is recorded in the tenant's audit log |
| `/operator/search?q=` | operators | one search (TEMPA-282, [operations.md](operations.md#operator-console-tempa-057)) across every tenant: tenants by id or name, people by e-mail, devices by name or id, at most 20 per kind, each linking to the tenant's page; the box is on every operator page and every search is recorded in the home tenant's audit log (`operator.search`) |
| `/operator/health` | operators | installation health: version, migration, row-level security, ClickHouse, config sync per tenant, mail, secret store, telemetry, 429s; refreshes every minute |
| `/operator/mcp-clients` | operators | the MCP clients that registered with Tempa's OAuth (TEMPA-099): name (the client's own claim), id, software, redirect URIs, registered, last used, active connections; no people |
| `/settings` | `tenant.settings` or `domain.manage` on the tenant itself (platform owners of the whole tenant) | **Settings** in the menu (TEMPA-270): goes to the first Settings tab: a module's (its `settingsLinks` slot) or **Limits and retention** (`/settings/limits`: the tenant's telemetry retention, and its features and limits read-only with where each value comes from), with a tab bar to **Sign-in and domains**, **Connected apps** and **Audit forwarding** |
| `/settings/sign-in` | platform owners of the whole tenant | the **Login policy** (`#login-policy`, TEMPA-067: which logins may sign in, with what each can prove about a second factor, **Require multi-factor authentication**, how long a web sign-in and a CLI device login last; **Save**, and **Back to the defaults**; a change that would lock the viewer out shows tempa-api's 409 explanation, [auth.md](auth.md#login-policy-tempa-067)), **Domains** (`#domains`, for `domain.manage` on the tenant): the tenant's e-mail domains with the TXT record to publish, status (not verified, verified, record gone), **Verify now**, **Joining** (a dialog for the join policy and the node people join) and **Remove** (confirmed), and a form to add one ([auth.md](auth.md#verified-domains-and-joining-by-e-mail-domain)); and **Admins and directories**, read-only: the bootstrap admins and the Entra directories |
| `/settings/connections` | platform owners of the whole tenant (Settings' **Connected apps** tab); anyone else is sent to `/me/connections` | **Connected apps** of the whole organisation: every member's MCP connections (`GET /v1/tenant/mcp-connections`), with the person each acts as, the app, where it returned to, login, connected, last used and when it ends, each with **Disconnect** (confirmed; that app signs in again, audited `mcp.token_revoke` *disconnected by a platform owner*); a link to your own under Me |
| `/settings/audit-forwarding` | platform owners of the whole tenant (`tenant.settings`, and `tenant.secrets` for the secret) | **Audit forwarding** to a SIEM (TEMPA-133, [audit.md](audit.md#forwarding-tempa-133)): without a destination, what forwarding does and **Set a destination**; with one, a status (Delivering, Waiting, Failing, Paused, Secret missing, or Not running when the installation turned the job off) with a sentence, then the kind (a webhook signed with HMAC-SHA256, or an OTLP/HTTP logs endpoint), the URL, whether its secret is stored (never its value), delivery on or paused, the last delivery, the entries waiting, the failures in a row with the last error and the next try, who changed it and when, and how often the job runs; **Change** and **Remove** (confirmed; the secret stays stored). The form: the kind, the URL (checked as tempa-api checks it: https on port 443, no credentials, query or fragment; tempa-api also checks the host is public), the webhook's signing secret (at least 16 characters, a password field) or the OTLP headers (one `Name: value` per line), **Deliver now** (untick to pause) and where to start (where delivery is now, the next entry, or the whole log). The secret fields always start empty: leave them empty to keep a stored secret; one is required when none is stored for that kind. **Save** asks for confirmation with the host, where it starts and that audit entries name people; it stores the secret first (`PUT /v1/tenant/secrets/{name}`), then the destination (`PUT /v1/tenant/audit/forwarding`), and tempa-api's refusal shows as its message in the dialog. While the installation's secret store is off, a destination cannot be set or changed and the page says so. No test event: tempa-api has no call for one. The same through MCP: `get_audit_forwarding`, `set_audit_forwarding`, `remove_audit_forwarding` |
| `/me/connections` | everyone signed in (**Connected apps** in the account menu and in the Me group) | **Connected apps** (TEMPA-099): the MCP clients connected as you in this tenant (name, where it returned to, login, connected, last used, when it ends), each with **Disconnect** (confirmed; the app signs in again to use Tempa); links to [mcp-clients.md](mcp-clients.md). A connection made with a pasted device token is not listed: revoke that device on **My devices** |
| `/me/servers[?connect=<endpoint>][&connected=<endpoint>]` | everyone signed in (**MCP servers** in the Me group; **Context** under What agents get for `config.read`) | the MCP servers the viewer signs in to themselves (`auth: per-user`, TEMPA-283, [auth.md](auth.md#signing-in-to-mcp-servers-yourself-tempa-283)), such as the second brain: each per-user endpoint of their profile and every sign-in they have, with the server's address, status (**Connected**, **Not connected**, **Needs a reconnect**), connected and last used; **Connect** or **Reconnect** (`POST /api/me/servers/connect`: tempa-web sets the browser's binding cookie `tempa_connect`, httpOnly, path `/v1/connections/callback`, ten minutes, asks tempa-api to start the flow with its hash, and the page opens the server's sign-in; the server sends the browser back to tempa-api, which returns here with `?connected=`), and **Disconnect** (confirmed; revoked at the server where it allows that). `?connect=` (the link the coding agent, SessionStart and `tempa status` show) highlights that server. A sign-in no longer in the profile can only be disconnected. The developer overview's next step is **Connect your company context** while one of the profile's servers is not connected |

The navigation shows only the items the viewer's roles allow (`web/src/lib/nav.ts`, mirroring
`tempa_api/auth/principal.py`; a test fails when the two disagree). The items sit in groups, each under a
heading (#620), and a group without items for the viewer is left out:

| Group | Items (route, who) |
|-------|--------------------|
| (top) | **Set up** (`/setup`, the first-run checklist on a page of its own) for the tenant's platform owners while the checklist is neither complete nor hidden; **Overview** (`/`) for everyone |
| Organisation | **Teams and repos** (`/teams`, `tree.read`), **People** (`/people`, `member.read`), **Devices** (`/devices`, `device.read`) |
| What agents get | **Standards and skills** (`/catalogue/library`, `config.read`; the library until the catalogue page exists), **Guardrails** (`/guardrails/exceptions`, `config.approve`, with the open exception requests as a badge; the exception requests until the Guardrails page exists), **Context** (`/me/servers`, `config.read`; the MCP servers page until the Context page exists), **Changes** (`/config`, `config.read`) |
| Insights | **Adoption and decisions** (`/insights`, `kpi.read`), **Work** (`/insights/work`, `work.read`) |
| Evidence | **Evidence report**, **Audit log**, **Decision trails**, **Privacy** (below) |
| Admin | **Settings** (`/settings`), **Operator console** (`/operator`), and the admin items of a module |
| Me | the viewer's own pages (below) |

The pages that moved keep their old URLs as permanent redirects in `web/next.config.ts`, with the query string:
`/tree` to `/teams`, `/nodes/<id>` to `/teams/<id>`, `/fleet` to `/devices`, `/dashboard` to `/insights` (a
`#kpi-*` anchor stays in the browser), `/work` and `/work/item` to `/insights/work` and `/insights/work/item`,
`/audit/evidence` to `/evidence`, `/audit/privacy` to `/evidence/privacy`, `/audit` to `/evidence/audit`,
`/exceptions` to `/guardrails/exceptions` and `/library` to `/catalogue/library`. Older e-mails and bookmarks
keep working. The top bar has no icon-only buttons: the viewer's name opens the **Account** menu with **Your
logins** (`/settings/logins`), **Connected apps** (`/me/connections`) and **Sign out**.

The operator console shows for operators
only, also for one who administers nothing in the tenant. A module's items show where `GET /v1/me` hands them
over (`menu`, [modules.md](modules.md#menu-items)); a module adds cards and tabs to the core's pages through its
slots ([modules.md](modules.md#slots-in-the-cores-pages)). The
**Evidence** group (TEMPA-288) holds **Evidence report** (`/evidence`, for platform owners and auditors of
the whole tenant, `evidence.read` on the tenant node; with *Download DPIA starter*, TEMPA-293,
the evidence module's documentation), **Audit log** (`/evidence/audit`, `audit.read`),
**Decision trails** (`/evidence/decision-trails`, for platform owners and auditors of the whole tenant,
`decision_trail.read` on the tenant node; also finds the sessions of a commit; a pull request and a session open on their
[timeline](telemetry.md#the-timeline), which works without scripts),
**Pull request checks** (`/evidence/trail-checks`, for the same readers; [trail-check.md](trail-check.md); one pull
request's check is `/checks/<id>`, where the status links to, for everyone who works on the repo's team)
and **Privacy** (`/evidence/privacy`, as the report); a node admin or an auditor of an opco or team sees the
audit log only. Last,
everyone signed in gets the **Me** group (TEMPA-277), in the side menu and in the phone-width drawer alike:
**My profile** (TEMPA-258) first, then **My devices**, **My work** (the work board, only for a viewer without
`work.read`, who has **Work** under Insights otherwise), **My decisions** (TEMPA-278),
**Notifications** (TEMPA-279), **Get started**, **Connected apps** and **MCP servers** (only without `config.read`,
who has the same page as **Context**). A developer-only account lands on **My profile** and gets the **Overview** with their setup status from the menu. A deep link to a section outside the viewer's roles says so before any call, and a 403 from
tempa-api renders as "Outside your part of the tree".

### Landing page per role (TEMPA-289)

Signing in without a `next` target opens `/`, and `/` sends some viewers to the page their role needs first
(`landingFor` in `web/src/lib/nav.ts`, a server-side redirect in `web/src/app/(app)/page.tsx`). The most
powerful role on the widest scope wins, so only a viewer with a single kind of role is sent on; a developer role
does not count, because it administers nothing:

| Viewer | Lands on |
|--------|----------|
| An operator of the installation with no role in the tenant (also one refused for missing MFA, who sees why) | `/operator` |
| A viewer whose roles open no admin page of the core, but a module's (an item of `menu` in `GET /v1/me`) | that module's first page |
| An auditor of the whole tenant with no other role | `/evidence` (Evidence report) |
| A team lead of exactly one team with no other role | `/teams/<team>` (the team hub) |
| A developer with no admin role, or a viewer without roles | `/me` (My profile) |
| Everyone else: platform owners, node admins, a team lead of several teams, standards owners, an auditor of an opco or team, and any combination (team lead and standards owner, operator and platform owner, operator and auditor) | `/` (Overview) |

Only `/` redirects, and never to `/`, so there is no loop. For a viewer who lands elsewhere, the menu's
**Overview** links to `/?view=overview`, which shows the Overview without the redirect. A deep link wins: after
sign-in the `next` target opens as it is. The Overview no longer says "Nothing to administer here" to a viewer with
a module's page or an operator; it links the module's pages instead.

### The team hub

A node's page, `/teams/<id>`, is the team's hub. On top of its repos, View as and effective profile with
Explain, it shows each of these only where the viewer's roles reach the node itself:

- **Adoption and devices**: the Overview's tiles for the node's subtree (`GET /v1/overview?node=<id>`), for team
  leads, node admins and platform owners; each opens Insights or Devices filtered to the node.
- **Links** to Guardrails, Context, Adoption and decisions and Changes with `?node=<id>`, each for whoever may
  open that section on the node. Today only Adoption and decisions filters on it; the other pages open as they
  are.
- **People**: who holds a role on the node itself (`member.read`), read only, with a link to People.
- **Devices**: the devices whose owner's default team is the node or below, with their sync state
  (`GET /v1/devices?node=<id>`, `device.read`), the first 20, the active ones first, with a link to Devices for
  the rest.

Every call the UI makes is listed in `API_CALLS` in `web/src/lib/api.ts` (tech spec §10.1), with its method;
`api/tests/test_mcp_server.py` fails when a call has no MCP tool.

## BFF proxy

Client components call `/api/tempa/<api path>` on tempa-web (`web/src/app/api/tempa/[...path]/route.ts`,
rules in `web/src/lib/bff.ts`), which adds the signed-in person's access token on the server and forwards to
tempa-api. It forwards only calls in `API_CALLS` marked `browser: true` (the People, Domains, Drafts, audit forwarding and operator
console calls), rebuilt from the registry: method (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`), path template, one
path segment per parameter, and only the query parameters the call lists in `query` (the delete's `confirm`, the
deletions' `pending`, a draft file's `path`). Anything else is 404. A
request that changes something must carry an `Origin` header equal to this app's origin (403 otherwise) and a
JSON body (415), on top of the `SameSite=Lax` session cookie. The one exception is a call marked `upload`
(`POST /v1/config/uploads`, TEMPA-082): its body is the file's bytes with an archive or
`application/octet-stream` content type (415 otherwise), at most 50 MiB (`MAX_UPLOAD_BYTES`; 413, a larger
`Content-Length` before the body is read), forwarded as is with `filename` and `title`. The page sends it with
`XMLHttpRequest` for the progress bar. `next.config.ts` raises the middleware's request body limit
(`middlewareClientMaxBodySize`, 10 MB by default) to 51 MB so such a body passes whole. Signed out, it answers 401 JSON (the middleware
does not redirect `/api/tempa/` to the login page). tempa-api checks every call against the person's roles as
always; the browser still never sees a token.

The tenant export is a file, not JSON for a component: the console posts a form (same origin only) to
`/api/operator/tenants/<id>/export`, which calls `POST /v1/operator/tenants/{id}/export` with the operator's
token on the server and streams the answer through as a download.

## Invites

An invite link is `<TEMPA_WEB_URL>/invite/<token>` ([auth.md](auth.md#invites)):

1. `/invite/<token>` (public) puts the token in a short-lived, signed httpOnly cookie (`tempa_invite`,
   `__Host-tempa_invite` in production, 1 hour; an unsigned or edited one is no invite, TEMPA-230) and
   redirects to `/invite`, so the token leaves the address bar at once (no referrer is sent) and never
   reaches client-side code.
2. `/invite` needs the normal sign-in: a signed-out person goes through `/login` and comes back.
3. It shows what the invite is before anything is accepted (TEMPA-222, `POST /v1/invitations/preview`):
   the organisation, who invited, the role and node, the address it was sent to and until when. For the
   signed-in address it offers "Accept the invite"; for another address a warning and "Accept as
   <address>" (developer invites; the form sends `confirm_mismatch`), or for a higher role no button: only
   the invited address can accept it. The button posts (same origin only) to `/api/invite/accept`, which
   calls `POST /v1/invitations/accept` with the token from the cookie and the person's session and drops the
   cookie.
4. Accepted, `/invite?accepted=<tenant>` shows the organisation by looking it up in the person's own tenants
   (`GET /v1/me/tenants`): nothing from the query is shown. The session stays in its organisation; the page
   offers "Switch to <organisation>" ([Several tenants](#several-tenants)). A failure shows why (unknown,
   expired, already used, withdrawn, another address).

A pending invite goes along only with a sign-in started for it (`next=/invite`): an invite cookie never
steers an unrelated sign-in into another organisation.

## Several tenants

A person who belongs to more than one tenant (TEMPA-066, [auth.md](auth.md#one-person-in-several-tenants))
gets a tenant switcher in the header, listing `GET /v1/me/tenants`; with one tenant it is not shown.

- The session cookie (signed) carries the chosen tenant (`tenant`, a tenant id or nothing for the tenant the
  sign-in belongs to). Server components (`getApi` in `web/src/lib/server-api.ts`) and the BFF proxy send it
  to tempa-api as `X-Tempa-Tenant` on every call; tempa-api checks the person belongs to it.
- Choosing a tenant posts the form to `/api/tenant` (same origin only). It calls `POST /v1/auth/login` with
  the chosen tenant, which answers 403 unless the person has a user there and records the switch in that
  tenant's audit log. Only then does the session change, and the person lands on the home page (node pages
  belong to one tenant). Choosing the sign-in's own tenant drops the session's tenant. A refused switch lands
  on the Overview with `?tenant_error=` (`not_member`, `cross_site`, `failed`), which says why (TEMPA-252).
- **Working in another tenant** (TEMPA-252): while the session works in a tenant other than the sign-in's own,
  a band across the top of every page says "Working in <tenant>" ("as partner" in a client of the person's
  partner tenant) with **Back to <own tenant>**, one click back. The side menu shows the current tenant's
  name under the logo.
- If the chosen tenant stops answering (the person was removed), the header offers "Back to your own tenant".
- A suspended tenant (TEMPA-055) is listed but greyed out: it cannot be switched into.
- Accepting an invite continues in the invite's tenant. A fresh sign-in starts in the sign-in's own tenant,
  or in the tenant asked for with `/login?tenant=<id>` (TEMPA-113, [Sign-in](#sign-in)).
- A sign-in without a tenant of its own (a Microsoft directory no tenant claims, `signin_tenant: null`)
  always keeps its tenant in the session; with several tenants it first lands on `/choose-tenant`, a list of
  the person's tenants that posts to `/api/tenant` like the switcher (TEMPA-113).

**A dedicated installation** (TEMPA-059, `"dedicated": true` in `GET /v1/me` and the operator answers,
[operations/dedicated.md](operations/dedicated.md)) has one tenant: `GET /v1/me/tenants` lists only it, so the
switcher never shows; and the operator console hides "New tenant". tempa-api refuses creating tenants there
anyway (404).

## Sign-in

Server-side OIDC authorization code flow with PKCE against Entra ID:

1. `/login` posts to `/api/auth/login`, which sets short-lived state, PKCE verifier, nonce and target cookies
   and redirects to Entra. `/login?tenant=<id>` (TEMPA-113) says *"Signing in to tenant <id>"* and adds the tenant
   in a signed cookie (`tempa_oidc_tenant`, 10 minutes), so the choice survives the round trip untampered.
2. Entra returns to `/api/auth/callback`. The state is checked, the code exchanged (verifier + client secret),
   the id_token verified (TEMPA-236: RS256 signature against Microsoft's published keys, the directory's own
   or with `TEMPA_WEB_ENTRA_MULTI_TENANT` every directory's; issuer, audience, expiry, the sign-in's nonce, and
   the same person as the access token; a failure is `id_token_invalid`, with the reason in the log as
   `entra sign-in refused: …`), and `POST /v1/auth/login` is called once with the new access token (and `X-Tempa-Tenant` when a tenant was
   asked for): tempa-api records `auth.login` in the audit log of the tenant entered and syncs the person's
   roles from their Entra groups in their directory's tenant. A tenant the person does not belong to, or a
   suspended one, sends them back to `/login` with the reason (`not_a_member`, `suspended`); otherwise the
   session keeps the tenant ([auth.md](auth.md#choosing-the-tenant-at-sign-in-tempa-113)).
3. The session lives in signed (HMAC-SHA256, `TEMPA_WEB_SESSION_SECRET`) httpOnly cookies: identity and token
   expiry, the access token, the refresh token. A cookie that does not verify counts as signed out. In
   production every cookie this app sets for sign-in is named `__Host-…` (TEMPA-230: `Secure`, `Path=/`, no
   `Domain`, so another host under the same site cannot plant or overwrite it), and the sign-in flow's state,
   verifier, nonce and target are signed like the session. For one release the middleware still reads a
   session under the old names (`tempa_session`, `tempa_access_token`, `tempa_refresh_token`), so nobody is
   signed out by the rename; signing in or out clears them. Removing a `__Host-` cookie needs `Secure` and
   `Path=/` again, which `expireCookie` in `src/lib/session.ts` sends (`cookies.delete` does not).
4. The middleware (Node.js runtime) sends everyone without a valid session to `/login`, and renews the access
   token with the refresh token when it is due, for the browser and for the request being rendered. A
   session ends when its tenant's login policy says (TEMPA-067, `session_hours`, 12 by default): the session
   cookie carries `endsAt` (for Microsoft: `session_hours` from `POST /v1/auth/login` after the sign-in; for
   Google, GitHub and e-mail: `session_expires_at` from tempa-api's token answer, also after each renewal), the
   cookies expire then, and the middleware sends the person to `/login` (`session_expired`) however often the
   tokens were renewed. A session from before carries no end and lasts 12 hours from its last renewal, as
   before. `/api/auth/logout` drops every auth cookie.

A sign-in the tenant's login policy refuses (a login it does not allow, or no proven MFA where it requires it,
[auth.md](auth.md#login-policy-tempa-067)) goes back to `/login` with `provider_not_allowed` or `mfa_required`;
the page says which, and that GitHub and e-mail links cannot prove a second factor.

With `TEMPA_WEB_ENTRA_MULTI_TENANT=true` (TEMPA-061) step 1 goes to the `organizations` authority, so people
of any company's Entra directory can sign in ([auth.md](auth.md#microsoft-for-any-organisation-tempa-061)).
When tempa-api says the person belongs to no organisation yet, `/login` says so (`no_organisation`), unless an
invite link is waiting: then the session is kept and the person continues at `/invite` to accept it. The same
callback also receives Entra's answer to an admin consent link (`admin_consent`): no sign-in, `/login` shows
that the organisation consented (or the refusal).

### Google and GitHub (TEMPA-062)

The login page also shows **Sign in with Google** and **Sign in with GitHub** for each provider tempa-api has
configured (`GET /v1/auth/providers`, asked server-side; a provider that is not configured is not shown, and
when only Google or GitHub is configured the Microsoft button is hidden). tempa-api runs those logins itself
and issues its own tokens ([auth.md](auth.md#google-and-github-tempa-062)); this app never sees a Google or
GitHub token or secret:

1. The button posts to `/api/auth/provider` (`provider`, `next`, and `tenant` when the page was opened as
   `/login?tenant=<id>`), which sets this app's own state, PKCE verifier and target cookies (the same cookies
   as the Entra flow) and sends the browser to tempa-api's `/v1/auth/<provider>/start` with the state and the
   S256 challenge. A pending invite (the `tempa_invite` cookie, [Invites](#invites)) goes along as `invite`, so
   the sign-in enters the invite's tenant.
2. tempa-api signs the person in at the provider, picks the tenant (or shows its own "Choose an organisation"
   page when they belong to several) and sends the browser back to **`/api/auth/provider/callback`** with a
   60-second login code, or with `error` (`cancelled`, `failed`, `no_organisation`, `not_a_member`,
   `suspended`, `conflict`, and the login policy's `provider_not_allowed` and `mfa_required`, TEMPA-067),
   which the login page explains (for example *"You are not part of a Tempa organisation yet. Ask your
   organisation's Tempa admin for an invite, then open the invite link."*).
3. The callback checks the state, redeems the code server-side at `POST /v1/auth/token` with the PKCE
   verifier, calls `POST /v1/auth/login` (the audit log's `auth.login`) and keeps the Tempa access and
   refresh tokens in the same signed cookies as Entra's, with `via: "tempa"` in the session. When the sign-in
   already accepted the invite (the provider verified the invited address) it continues at `/invite` showing
   what was joined.
4. The middleware renews a `tempa` session's access token at tempa-api (`POST /v1/auth/token`,
   `grant_type=refresh_token`) instead of at Entra; the sign-in ends after the tenant's `session_hours` (else
   `TEMPA_USER_SESSION_HOURS`, 12) on tempa-api, or earlier when the person's user or tenant goes away, the
   tenant is suspended or its login policy no longer allows the login. Requests that arrive together with the
   same refresh token share one refresh in a process; across replicas tempa-api's grace window answers the
   second one (docs/auth.md "Refresh grace window").

The browser reaches tempa-api for step 1 at `TEMPA_WEB_API_PUBLIC_URL`, by default `TEMPA_WEB_URL` (in the
clusters tempa-api serves `/v1/` on the same host); local development sets it to tempa-api's own address.

### E-mail (TEMPA-063)

When tempa-api offers the e-mail sign-in (`email` in `GET /v1/auth/providers`: only with a real mail
transport, [auth.md](auth.md#e-mail-link-and-code-tempa-063)), the login page shows an **E-mail address**
field with **E-mail me a sign-in link** below the other buttons. The form posts to `/api/auth/provider` like
the Google and GitHub buttons (`provider=email`, `next`, `tenant`, `email`), which sets the same state, PKCE
and target cookies and answers **307** to tempa-api's `/v1/auth/email/start` with the state and challenge in
the query: the browser posts the form again there, so the address never appears in a URL. From then on the
person is on tempa-api's pages: *"If the address can sign in, a link and a code are on their way"*, with a
field for the 6-digit code (for a mail read on another device). The link (in the same browser) or the code
ends at `/api/auth/provider/callback` with a login code, exactly as for Google, and a pending invite
(`tempa_invite`) goes along the same way.

### A sign-in that creates an organisation (TEMPA-105)

A form that posts to `/api/auth/provider` with `signup=1` starts a sign-in to create an organisation: the same
state, PKCE and target cookies as a sign-in, then tempa-api's `/v1/auth/<provider>/start?signup=1` (Microsoft
too, through tempa-api's `/v1/auth/entra/start`, unlike a normal Microsoft sign-in). What tempa-api does after
the login is its tenant lifecycle's (`TenantLifecycle.offer_signup`, [modules.md](modules.md#core-interfaces-interface-11));
the core alone offers none. A refusal that a module's page explains goes to that page (its `loginErrorPages`
slot), any other to `/login`. The product's name and copy for public pages live in one file,
`web/src/lib/product.ts` ([Domain and naming](#domain-and-naming-tempa-100)).

Entra setup: either one registration for web and api (the scope is then
`api://<client-id>/access_as_user openid profile email offline_access`) or the two registrations in
[auth.md](auth.md) (default scope `api://tempa/access_as_user openid profile email offline_access`). The web
redirect URI is `<TEMPA_WEB_URL>/api/auth/callback`, and tempa-api's `TEMPA_ENTRA_AUDIENCES` must accept the
access token's audience.

## Settings

| Variable | Default | What |
|----------|---------|------|
| `TEMPA_API_URL` | `http://127.0.0.1:8000` | tempa-api base URL, reached server-side only (in the cluster: the internal service URL) |
| `TEMPA_WEB_URL` | none | public URL, e.g. `https://tempa.example.com`; all redirects are built from it (never from request headers) and the redirect URI derives from it |
| `TEMPA_WEB_ENTRA_TENANT_ID` | none | Entra directory (tenant) id |
| `TEMPA_WEB_ENTRA_CLIENT_ID` | none | client id of the web registration |
| `TEMPA_WEB_ENTRA_CLIENT_SECRET` | none | its client secret, from the secret store |
| `TEMPA_WEB_ENTRA_SCOPES` | `api://tempa/access_as_user openid profile email offline_access` | scopes requested at sign-in |
| `TEMPA_WEB_ENTRA_REDIRECT_URI` | `<TEMPA_WEB_URL>/api/auth/callback` | only to override the derived redirect URI |
| `TEMPA_WEB_ENTRA_MULTI_TENANT` | `false` | `true`: sign in through the `organizations` authority, Microsoft for any organisation (TEMPA-061); only together with tempa-api's `TEMPA_ENTRA_MULTI_TENANT` ([auth.md](auth.md#microsoft-for-any-organisation-tempa-061)) |
| `TEMPA_WEB_API_PUBLIC_URL` | `TEMPA_WEB_URL` | tempa-api's public address, where the browser starts a Google or GitHub sign-in (TEMPA-062); only needed when tempa-api is not on this app's host (local development: `http://127.0.0.1:8000`) |
| `TEMPA_WEB_OIDC_ISSUER` | none | the same issuer as tempa-api's `TEMPA_OIDC_ISSUER` when the installation signs in with its own OIDC provider (TEMPA-336, [auth.md](auth.md#your-own-oidc-provider-tempa-336)): its origin joins the Content-Security-Policy's `form-action`, so the sign-in can continue to the provider's page |
| `TEMPA_WEB_SESSION_SECRET` | dev key outside production | HMAC key for the cookies, at least 32 characters; **required in production**: without it, or with a shorter one, the server exits at start (`tempa-web cannot start: …`, TEMPA-236) and the pod never becomes Ready |
| `TEMPA_WEB_CONFIG_REPO_URL` | none | the config repo the "edit" links point at, for example `https://github.com/acme/tempa-config`; unset: no links for the home tenant without a source of its own |
| `TEMPA_WEB_CONFIG_BRANCH` | `main` | its branch |
| `TEMPA_WEB_DEV_TOKEN` | none | local development only, see below; ignored by a production build |
| `TEMPA_WEB_FUNNEL_TOKEN` | none | bearer token for counting public page views (`POST /v1/funnel/visits`), the same value as tempa-api's `TEMPA_FUNNEL_TOKEN` (TEMPA-234). Unset: no view is counted |
| `TEMPA_WEB_SECURITY_CONTACT` | none | `/.well-known/security.txt` contacts (RFC 9116): comma-separated `mailto:`, `https://` or `tel:` URIs. Unset or one invalid entry: the file answers 404 (TEMPA-129) |
| `TEMPA_WEB_SECURITY_EXPIRES` | 364 days after the request | the file's `Expires` (ISO 8601); set a fixed date and renew it, so a forgotten file shows as stale |
| `TEMPA_WEB_SECURITY_POLICY_URL` | none | an `https://` URL of the disclosure policy (`Policy:`) |
| `TEMPA_WEB_CSP_MODE` | `report-only` | the Content-Security-Policy: `report-only` reports violations without blocking them, `enforce` blocks them ([Content-Security-Policy](#content-security-policy-tempa-175)) |
| `TEMPA_WEB_THEME` | `orange` | the site's theme: `orange` (Forge orange), `temper` (Temper blue) or `red` (Devleaps red). The public pages always wear it; it is also the console's theme for anyone who has not picked one ([Themes](#themes)). Any other value is a configuration error: every page fails until it is fixed |
| `TEMPA_WEB_CONTACT_URL` | `mailto:hello@devleaps.nl` (the maker's mailbox) | where public pages send a visitor who wants to talk to someone, in the footer, on the contact page and on the "what we collect" page: an `https://` or `mailto:` URL; anything else falls back to the default (TEMPA-105). An installation run by anyone else sets its own |
| `TEMPA_WEB_SOURCE_URL` | none | the open-source repository, an `https://` URL such as `https://github.com/Devleaps/tempa`. Set: the public header links to it ("GitHub"), and a module's home page may use it (`sourceUrl()`) to say Tempa is open source. Unset or not https: neither appears |

Entra sign-in is off until tenant, client id, secret and a redirect (`TEMPA_WEB_URL` or the explicit URI) are
all set; the login page then says so. Google and GitHub need no setting here: they are on when tempa-api has
them ([auth.md](auth.md#google-and-github-tempa-062)) and tempa-web knows tempa-api's public address.

## Domain and naming (TEMPA-100)

The product is **Tempa**, "Tempa by Devleaps" where the maker matters. One host per
environment serves everything:

| Host | Paths | Served by |
|------|-------|-----------|
| the installation's host, such as `tempa.example.com` | `/v1/`, `/mcp`, `/device`, `/.well-known/`, `/healthz`, `/readyz` | tempa-api |
| the same | everything else: the public pages for everyone, the admin app after sign-in | tempa-web |

The ingress sends every path tempa-api does not own to tempa-web, so a new public page needs no ingress
change; it only needs to be in `web/src/lib/public-paths.ts`. The name, maker, domain, tagline and description
live in `web/src/lib/product.ts`; the root layout's metadata (title, description, Open Graph) and
`public/site.webmanifest` use them (a test keeps the manifest in step).

Search engines see the production host's public pages only. `/robots.txt` allows the pages in `SITE_PAGES`
and disallows everything else; on any other host (staging, a local run) it disallows everything and names no
sitemap. `/sitemap.xml` lists the same pages. Both, and `metadataBase`, take the site's origin from
`TEMPA_WEB_URL`, else `https://tempa.devleaps.nl`.

## The public home page (TEMPA-101)

The core has no public home page: `/` is the console, and a visitor without a sign-in goes to `/login` like on
any console page. A module may bring one as its public page `home` (`modules/<id>/web/public-app/home/`,
[modules.md](modules.md#console-pages)); Devleaps' own site does, in the cloud module, with its packages and
prices. The build knows from `src/generated/module-pages.ts`, which `scripts/modules.mjs` writes
(`HAS_HOME_PAGE` in `lib/home.ts`).

With a home page, `/` serves two audiences. The middleware checks the sign-in first: with a session the gate
would accept (verified cookies, not a dev session in production, not past its end; an access token that is due
still counts, the gate renews it), `/` is the admin overview as before. Without one, it rewrites `/` to `/home`,
the public home page, instead of redirecting to `/login`. `/home` is public on its own too, with `/` as its
canonical URL. A Kubernetes probe of `/` (user agent `kube-probe/…`, the clusters' readinessProbe) gets what
`/api/health` answers, a plain 200, from the middleware itself: readiness never waits on the home page or on
tempa-api. Pointing the probes at `/api/health` is still the cleaner setup.

The public pages share one frame (`components/public-shell.tsx`): a header with the logo, `PUBLIC_NAV` from
`lib/product.ts`, **Sign in** and the call to action (a disclosure menu below `md`, no script), and a footer.
The call to action is **Apply for access** (`/contact?kind=demo`, TEMPA-109), unless a module gives another (its
`publicAction` slot, [modules.md](modules.md#slots-in-the-cores-pages)); one that fails counts as none. The harnesses the public pages name come from `HARNESSES` in `lib/product.ts`, which
a test keeps in step with the capability matrix (`api/tempa_api/harnesses.json`): a harness is only called
supported once Tempa serves it.

Pricing is a module's page too. `PRICING_PUBLIC` in `lib/product.ts` is true only when a module brings
`/pricing`; then the navigation, the positioning pages and the sitemap link it. Without it
no page links `/pricing`.

A view counts as `home` in the funnel (TEMPA-108), for the rewritten `/` and for `/home`; Kubernetes probes
(`kube-probe`) and other robots do not count.

## Positioning pages (TEMPA-103)

`/why` and its pages are data in `web/src/lib/positioning.ts` (`WHY_HUB`, `WHY_PAGES`), rendered by
`components/positioning.tsx` in the public shell: a lead, an optional comparison table (caption, column and row
headers), sections of paragraphs or points, the call to action and links to the other pages. To change the
copy, change the data; to add a page, add an entry (the route, the sitemap and the "Read on" links follow).

The copy follows rules a test checks on every page (`positioning.test.ts`): a harness is named as supported
only when `HARNESSES` says so (Gemini CLI is "planned"); no "AI Act compliance", "compliant" or "certified"
(the one allowed phrase is "does not make you compliant"); no prices. Other vendors are described by what their
settings do, never by their prices or roadmap.

## Public docs (TEMPA-104)

`/docs/<page>` renders a file of this folder, read at request time, so the docs have one source. Only the
allowlist in `web/src/lib/docs.ts` (`DOC_GROUPS`) is public: `install`, `cli`, `config`, `profiles`, `library`,
`policies`, `hooks`, `mcp-proxy`, `mcp-server` and `mcp-clients`. Everything else here (operations and runbooks,
`auth.md`, `telemetry.md`, `mcp.md`, `web.md`, security) is not on the site: it is read in the repository. To publish another page, add it to `DOC_GROUPS` and to the `!docs/<file>` exceptions in
`.dockerignore`; a test fails while the two lists differ, and checks that every page renders with one `h1`,
only safe links and anchors that exist. Before adding a page, read it as a stranger would: no internal hosts
beyond the public ones, no runbook steps, no personal data.

- **Rendering.** `lib/markdown.ts` parses the file into data (headings, paragraphs, lists with nested content,
  tables, code, quotes) and `components/docs-view.tsx` renders it as React elements, never as raw HTML.
  HTML comments are dropped. Headings get GitHub's ids (`headingSlug`, deduplicated with `-1`), so existing
  `file.md#anchor` links keep working.
- **Links.** A link to another public page becomes `/docs/<page>#anchor`; a link to a page that is not public,
  or to any other file in the repository, is shown as its text (`docHref`). Web links open in a new tab.
- **The image.** `.dockerignore` lets only the allowlisted files into the build, `web/Dockerfile` copies them,
  and `outputFileTracingIncludes` in `next.config.ts` puts them into the standalone bundle (`/app/docs`); the
  server reads them at `<cwd>/../docs` (`lib/docs-source.ts`).

## Trust pages (TEMPA-107)

Linked from the public footer (`trustPages()` in `web/src/lib/module-slots.ts`): the core's own, `/security` and
`/privacy/collected` (`TRUST_PAGES`), then the trust pages of the build's modules (the slot `trustPages`,
[modules.md](modules.md#slots-in-the-cores-pages)). The core's content is data in `web/src/lib/trust.ts`,
rendered by `components/trust-view.tsx`.

- **`/security`**: the measures in place, taken from the *mitigated* rows of
  [security/threat-model.md](security/threat-model.md) (tenant isolation by row-level security, encrypted
  tenant secrets, the append-only audit log, pseudonymised telemetry, sign-in and sessions, the browser, EU
  hosting) and what client-side enforcement means; then `SECURITY.md` itself, rendered like a doc with its
  headings one level down. `SECURITY.md` is copied into the image
  (`web/Dockerfile`) and traced into the bundle (`next.config.ts`); without it the page still points at
  `security.txt`.
- **`/sub-processors`** and **`/legal`**: a hosted service's sub-processors and the status of its terms of
  service, privacy policy and DPA describe that service, not Tempa's code, so they are not in the core. Tempa
  Cloud's module brings them as public pages (`web/public-app/`, [modules.md](modules.md#console-pages)), with
  their data, the legal drafts they follow and their tests, and lists them in the footer and the sitemap through
  the slot `trustPages` and `MODULE_PUBLIC_PAGES`. Without such a module neither page exists and nothing links
  them; "What Tempa collects" links the trust pages the build has.

`trust.test.ts` checks that the core's pages carry no placeholder or unconfirmed fact, that no page claims
compliance or a certificate, and that the footer lists only the trust pages the core serves itself.

## Contact requests (TEMPA-109)

`/contact` asks what the visitor wants (a demo, an enterprise offer, a question), their name, work e-mail,
company, role, team size and a message; `?kind=` preselects the first. It asks tempa-api whether the form is on
(`GET /v1/contact`, at most 0.8 seconds) and shows the contact link instead while it is off. The form is plain
HTML (no script, no cookie) and posts to `/api/contact`, which:

1. refuses a post whose `Origin` is not this app's (`?error=cross_site`);
2. reads the fields and sends an incomplete form back (`?error=invalid`) without asking tempa-api;
3. forwards it to `POST /v1/contact` with the visitor's `X-Forwarded-For`, so tempa-api's limit per client
   address counts the visitor, not this app;
4. redirects (303) to `/contact?sent=1`, or `?error=invalid|rate_limited|unavailable|failed`: an error code,
   never the visitor's data.

Below the form (or in its place while it is off), the contact page links to the installation's contact
(`TEMPA_WEB_CONTACT_URL`, shown as its address when it is a `mailto:`), and so does the footer of every public
page. A module's home page may offer more channels of its own.

A hidden honeypot field (`website`) goes along; tempa-api drops a request that fills it, answering as if it
were filed. Each page view carries a fresh `request_id`, so a double submit files one opportunity. The
public pages' call to action is **Apply for access** (`/contact?kind=demo`) unless a module gives another, and
the footer's **Contact** goes here. Who files the requests: [operations.md](operations.md#contact-requests-tempa-109).

## Security headers and security.txt (TEMPA-129)

Every page and route sends `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
`Referrer-Policy: same-origin` and `Strict-Transport-Security: max-age=31536000; includeSubDomains`
(TEMPA-230; browsers ignore it on plain http) (`next.config.ts`) and the Content-Security-Policy below (the
middleware); tempa-api sends the same on its answers (`api/tempa_api/security_headers.py`, with
`Referrer-Policy: no-referrer`). `/.well-known/security.txt` is public (no sign-in) and built from the settings above; in the
clusters Traefik sends `/.well-known/` to tempa-api, so the file needs a more specific route to tempa-web
(TEMPA-174). The threat model is [security/threat-model.md](security/threat-model.md).

## Content-Security-Policy (TEMPA-175)

The second line behind rendering tenant- and partner-written Markdown as React elements (threat model T-WEB-7):
a browser runs only the scripts this app shipped.

**tempa-web** (`web/src/lib/csp.ts`, set by `web/src/middleware.ts` on every answer the middleware sees):

```
default-src 'self';
script-src 'self' 'nonce-<fresh per request>' 'strict-dynamic';      (+ 'unsafe-eval' under next dev only)
style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self';
object-src 'none'; base-uri 'self';
form-action 'self' [TEMPA_WEB_API_PUBLIC_URL's origin] https://login.microsoftonline.com
            https://accounts.google.com https://github.com [TEMPA_WEB_OIDC_ISSUER's origin];
frame-ancestors 'none'; report-uri /api/csp-report; report-to csp
```

- The middleware makes a 128-bit nonce per request and passes the policy on to the rendering as a request
  header; Next.js takes the nonce from it and puts it on every script it renders (its chunks, the inline
  flight data). `'strict-dynamic'` lets those scripts load the chunks they need. Every page is rendered per
  request (the root layout is `force-dynamic`), so no page is served with a stale nonce.
- `style-src 'unsafe-inline'` stays: React's `style` attributes (charts, progress bars) need it, and style
  injection cannot run code.
- `form-action` also governs the redirects after a submit: the sign-in forms go to `/api/auth/*`, then to
  tempa-api's start and from there to Microsoft, Google or GitHub. A new sign-in provider (or a provider
  that redirects to another host first, such as a federated directory's own sign-in page) goes into
  `SIGN_IN_ORIGINS`. A module's payment pages and the GitHub App install are script navigations
  (`window.location`), which `form-action` does not cover.
- `/api/csp-report` takes the browsers' violation reports (both the `report-uri` and the Reporting API
  format, at most 16 KB) and logs one line each, `csp violation: <directive> blocked <origin or keyword> on
  /<first path segment>`, 30 lines a minute per pod at most. Nothing else of the report is logged (the page's
  further path or query can hold a token).
- Static files (`/_next/static`, images, fonts) are outside the middleware's matcher and get only the
  `next.config.ts` headers.

**tempa-api's own pages** (`api/tempa_api/csp.py`, set by `SecurityHeadersMiddleware` on every answer): the
device page, the sign-in choices, the e-mail sign-in, a module's forms and the MCP consent have no script, so:

```
default-src 'none'; style-src 'unsafe-inline'; img-src 'self';
form-action 'self' [TEMPA_WEB_URL's origin, when it is another] https://login.microsoftonline.com
            https://accounts.google.com https://github.com [TEMPA_OIDC_ISSUER's origin];
frame-ancestors 'none'; base-uri 'none'; object-src 'none'
```

The MCP consent adds the client's registered redirect URI's origin to `form-action` (Allow and Deny redirect
there) and on no other page. FastAPI's `/docs` and `/redoc` (Swagger UI from a CDN; not routed to tempa-api
in the clusters) keep only the baseline.

### Report-only first, then enforce

| Setting | Values | What |
|---------|--------|------|
| `TEMPA_WEB_CSP_MODE` (tempa-web) | unset or `report-only` (default), `enforce` | report-only sends the policy as `Content-Security-Policy-Report-Only` and enforces only `frame-ancestors 'none'; object-src 'none'; base-uri 'self'` (report-only cannot refuse frames). Any other value enforces: a typo never weakens it |
| `TEMPA_CSP_MODE` (tempa-api) | `report-only` (default), `enforce` | the same for tempa-api's pages (baseline `... base-uri 'none'`); another value refuses to start |

1. **Report-only** (the default after this release): deploy, then on staging use every page type (the public
   pages, a sign-in with each provider, the admin pages, a draft's editors, the operator console, the device
   login `tempa login`, an MCP connection) with the browser's console open, and read tempa-web's pod logs for
   `csp violation:` lines. Fix the cause in the app, or widen the policy in `csp.ts` with a reason. Do the same
   in production for a few days.
2. **Enforce**: set `TEMPA_WEB_CSP_MODE=enforce` and `TEMPA_CSP_MODE=enforce` on staging (both
   Deployments), check the same paths and the logs again, then production. Keep watching the `csp violation:` lines:
   in enforce mode each one is something the browser blocked.

To change the policy, edit `contentSecurityPolicy` in `web/src/lib/csp.ts` (or `page_policy` in
`api/tempa_api/csp.py`), keep `script-src` without `'unsafe-inline'` and `'unsafe-eval'`, and update the tests
(`web/src/lib/csp.test.ts`, `web/src/middleware.test.ts`, `api/tests/test_security_headers.py`) and this
section.

## Themes

The look is the Tempa design system in [design-system/](design-system/README.md): dark-first ("the forge"),
Archivo for headlines, Hanken Grotesk for text, Martian Mono for codes and eyebrows (all three self-hosted in
`web/src/fonts`), pill buttons and one hot accent colour. It comes in three themes that share every token and
differ only in colour:

| Id | Name | Accent |
|----|------|--------|
| `orange` | Forge orange (the default) | `#FF7A1A` |
| `temper` | Temper blue | `#5B8CFF` |
| `red` | Devleaps red | `#FF4648` |

- **The public site** (home, docs, why, trust pages, sign-in, and the modules' public pages) always wears the theme in
  `TEMPA_WEB_THEME`, read per request: the root layout sets it as `data-theme` on `<html>`. Changing it is a
  setting, not a release.
- **The console** has a theme picker at the foot of the side menu (also in the phone drawer): a small button
  with the current theme that opens a list of the three. The choice is per browser, in the cookie `tempa-theme`
  (`orange`, `temper` or `red`, a year, `SameSite=Lax`); without one, the console wears the site's theme. The
  console layout reads it on the server and sets `data-theme` on the console's shell, so the first paint is
  already in the chosen theme; picking applies at once, without a reload. An old `light` or `dark` value from
  the former light/dark switch counts as no choice. A branded client's console has no picker (see below).
- **Light mode (console only).** Under the theme picker sits a three-way switch: Dark (the default), Light, or
  System (follow the operating system's `prefers-color-scheme`). It works with every colour theme. The choice
  is per browser, in its own cookie `tempa-mode` (`dark`, `light` or `system`, a year, `SameSite=Lax`); the
  console layout sets it as `data-mode` on the console's shell next to `data-theme`, and sets the browser bar
  colour and `color-scheme` to match (for System, one per `prefers-color-scheme`). `<html>` follows the shell
  through `:has()`, so scrollbars and overscroll match too. The public site stays dark.

  Light mode keeps every token name and changes only values: a cooled-steel ground (the plate's greys, never
  cream), white cards, near-black text, and as the accent the theme's `plate-accent-ink` (`#B4470A`, `#2F5BD3`,
  `#C8282B`), which is deep enough to carry white text, so `on-accent` is white in light mode. Status and
  verdict colours get darker values so they read as text on white; every text colour is at least 4.5:1 on the
  page and on cards. The rules are in `globals.css` after the theme blocks; the System block repeats the Light
  block inside a media query, and `test/light-mode.test.ts` keeps the two the same, fails when a theme gains a
  colour that light mode does not set, and checks the contrast.

- **Branded clients (#676).** A partner's client can carry its own display name, logos and accent colours,
  set by the partner (Tempa Cloud). The console layout
  reads `GET /v1/tenant/branding` on the server and sets `data-brand` with the derived colours as `--brand-*`
  custom properties on the shell, next to `data-theme` and `data-mode`, so the first paint is right; the
  viewer's theme and mode still apply to everything but the accent family. The side menu shows the client's
  logo and name at its top and "Powered by Tempa · Devleaps" at its foot, in the theme picker's place (the
  brand's colours override the theme, so the picker would do nothing), above the Dark / Light / System switch,
  which stays; the phone drawer has the same foot, and the phone-width bar shows Powered by under the name.
  The client's favicon replaces Tempa's. The
  sign-in page (`?tenant=`), the invite page and the choose-tenant page read the public
  `GET /v1/branding/{tenant}`; images come from `/api/branding/<tenant>/<asset>` on this app's origin. A
  tenant without branding renders exactly as before. The derivation is in
  [design-system](design-system/README.md#derived-themes-for-branded-clients).

The tokens are in `src/app/globals.css`, copied from `docs/design-system/tokens.css` (regenerate that from
`tokens.json` and copy the theme blocks over when the design changes). Tailwind's colours map onto them in
`@theme inline` (`bg`, `bg-elev`, `bg-inset`, `bg-selected`, `fg`, `fg-muted`, `fg-subtle`, `line`, `accent`,
`on-accent`, `err`, `warn`, `ok`, `verdict-*`, `series-*`, ...), so a utility resolves on its own element and
follows the nearest `data-theme`. Use those in components, never fixed colours, and text on the accent is always
`on-accent`.

## Choosing a node, harness names and confirmations

- **Every node choice** (the dashboard, work board, audit and people filters, subscribing a pack, a domain's join
  node, the kill switch, a draft's preview and canary nodes, adding to a node, a new node's parent, moving a node,
  the policy test and explain panels) uses one picker, `components/node-picker.tsx`: a text field over a list of
  the tree, each node indented by its level with its kind's icon, name and id. Typing filters by name or id and
  keeps a match's parents; the arrows, Home, End, Enter, Escape and Tab work as in any combobox. It takes one node
  or several (the canary nodes), and posts its choice as a hidden field in a plain form. `test/ui-patterns.test.ts`
  fails on the old patterns (indented options, a datalist, a node select, radios or checkboxes over nodes).
- **Harnesses** show by name ("Claude Code 2.1.3"), never by id, everywhere, the Fleet page included
  (`lib/harness.ts`).
- **Every delete or remove** in an editor (an asset, a skill's file, a node, a node's setting, a policy bundle or
  file, a draft's file, the draft itself) asks in a dialog first (`ConfirmDialog` in `components/dialog.tsx`),
  never with a second click on the same row.

## Links to the config repo

tempa-api returns the file of every node (`source` on `/v1/nodes`) and, with the effective profile, of every
asset and node in it (`sources`). Files link to `<repo>/blob/<branch>/<path>`, folders (policy bundles) to
`/tree/`. Without a live config version a node links to a GitHub code search for its id.

## Local development without Entra

```sh
createdb -h 127.0.0.1 -p 55432 -U tempa tempa_web_dev
cd api
export TEMPA_DATABASE_URL=postgresql+psycopg://tempa@127.0.0.1:55432/tempa_web_dev
export TEMPA_TOKEN_SECRET=local-dev-token-secret-at-least-32-bytes
uv run alembic upgrade head
uv run python ../scripts/web-dev-seed.py          # prints a TEMPA_WEB_DEV_TOKEN per persona
uv run uvicorn tempa_api.main:app --port 8000

# another shell
TEMPA_WEB_DEV_TOKEN=<one of the tokens> pnpm --filter @tempa/web dev    # http://localhost:3100
```

The seed script publishes the API's test fixture config (or the repo given as argument), signs in a few
personas through the same Entra-group sync a real login uses (platform owner, auditor, NL node admin,
platform team lead, developers), gives them devices with heartbeats, and mints a 30-day device token for
each. The login page then offers "Sign in with the dev token": the web app calls `POST /v1/auth/login` with
it and from then on behaves exactly as with an Entra token, marked "dev sign-in" in the top bar. Switch
persona by restarting with another token. `next start` and the Docker image run with
`NODE_ENV=production`, where the token is ignored, the dev route answers 404 and a dev session cookie is
refused. A dev token is a device token, so it is never an operator: the operator console needs a real Entra
sign-in of an address in `TEMPA_OPERATORS`.

## Build and run

```sh
pnpm --filter @tempa/web test          # vitest: navigation by role, why helpers, API client, BFF proxy, people, operator console, cookie signing
pnpm --filter @tempa/web build
docker build -f web/Dockerfile -t tempa-web .
```

The image runs the standalone server as uid 10001 from `/app` (`node web/server.js`) on port 3100. It only
writes to `/app/web/.next/cache`, so it runs with a read-only root filesystem and an `emptyDir` there. Its code
belongs to root, and it has no shell and no npm (TEMPA-174, [deploy-hardening.md](operations/deploy-hardening.md#images)):
debug with `kubectl debug` and an ephemeral container, not `kubectl exec ... sh`.
Readiness and liveness: `GET /api/health` (200, does not call tempa-api).
