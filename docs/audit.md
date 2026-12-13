# Audit log

Every change and every login lands in `audit_log`, an append-only, hash-chained table.

## Guarantees

- **Insert-only in the database.** Triggers reject `UPDATE`, `DELETE` and `TRUNCATE` for every role,
  including the table owner. tempa-api connects as an app role that only has `SELECT` and `INSERT` on the
  table and owns nothing, so it cannot drop the triggers either: set `TEMPA_DB_APP_ROLE` when running the
  migrations and they grant exactly that (TEMPA-172, [operations.md](operations.md#database-roles-tempa-172)).
- **One exception: a deleted tenant's log (GDPR).** Deleting a tenant (TEMPA-055) deletes its audit rows too,
  since they hold its people's e-mail addresses. The only way is the migration-owned function
  `purge_tenant_audit_log(tenant)` (migration 0011): it refuses unless the tenant's status is `deleting`
  (which only the operator's delete sets, after a suspension and a confirmation), marks the transaction for
  exactly that tenant, and the trigger lets a `DELETE` through only for rows of the marked tenant, only from
  inside that function and as its owner (migration 0053). tempa-api's role cannot run it (TEMPA-227): the
  daily purge job does, as the schema owner, for tenants `deleting` for 24 hours whose other rows are gone
  (`python -m tempa_api.audit purge`, [operations.md](operations.md#audit-purge-job-tempa-227)), and records
  `tenant.audit_purge` in the home tenant. `UPDATE`, `TRUNCATE` and every other `DELETE` stay refused. The other tenants' chains are untouched (each tenant has
  its own chain), and the home tenant keeps the record of the deletion (`tenant.delete`: tenant id, operator,
  row counts; nothing personal). Chosen over tombstones with the personal fields blanked: rewriting rows
  breaks the chain, and the metadata left would serve nobody once the tenant is gone.
- **Tamper evidence.** Each row stores the hash of the previous row:
  `hash = sha256(prev_hash + canonical_json(tenant_id, at, actor, action, target, node_path, channel, details))`,
  starting from 64 zeros. Writers take a transaction-level advisory lock so the chain never forks.
- **Verification.** `python -m tempa_api.audit verify` recomputes the chain and exits non-zero at the first
  row that was edited, removed or re-ordered. Run it from a CronJob and alert on failure.

## Events

| Action | When | Channel |
|--------|------|---------|
| `config.publish` | a config version goes live (TEMPA-007); `details.source` and `details.bundle` say where it came from and which stored tree it is (TEMPA-078); a published draft (TEMPA-084) adds `details.draft`, `title` and `revision`, and one made from an uploaded package (source `upload`, TEMPA-082) `details.upload` (`filename`, `sha256`, `size`, `format`) | `webhook` / `catch-up` / `api` / `mcp` |
| `config.upload` | a config package was uploaded and became a draft (TEMPA-082; target the draft; `details.filename`, `sha256`, `size`, `format`, `stripped`, `skipped`, `base`, `title`, `files`, `valid`); recorded instead of `config.draft_create` | `api` / `mcp` |
| `config.draft_create` | a config draft was started (TEMPA-084; `details.title`, `details.base`); its edits are `config.draft_edit`, its publish is `config.publish` | `api` / `mcp` |
| `config.draft_edit` | a config draft changed (TEMPA-098; target the draft): `details.op` (`put_file`, `delete_file`, `rename_file`, `rebase`, or `tree`, `assets`, `policies` for the editors' operations with `details.done`), `details.paths` (at most 20), `details.revision`, `details.valid`; never file content. An edit that changes nothing is not recorded | `api` / `mcp` |
| `config.draft_discard` | a config draft was closed without publishing (`details.title`, `details.revision`) | `api` / `mcp` |
| `config.stage` | a draft was published to canary nodes first (TEMPA-091; target the staged version's ref): `details.rollout`, `nodes`, `version`, `draft`; its promotion to every node is a `config.publish` with `details.rollout` | `api` / `mcp` |
| `config.rollout_abort` | a staged rollout ended without a promotion: aborted by a person (`details.reason`) or superseded by another version going live (`details.superseded_by`) | `api` / `mcp` / `webhook` / `catch-up` |
| `kill_switch.engage`, `kill_switch.release` | a kill switch on the tenant or a node (target the node, on its path; TEMPA-091): `details.switch`, `mode` (`last_good`, `minimal`), `fallback` (the version served), `reason` | `api` / `mcp` |
| `config.approve`, `config.approval_withdraw` | someone approved a draft's revision, or withdrew their approval (TEMPA-088; target the draft, on the path of its level): `details.revision`, `level`, `approvals` (the count with this one), `required`. A publish with approvals lists them in `config.publish`'s `details.approvals`, `approvals_required` and `level` | `api` / `mcp` |
| `config.export`, `config.import`, `config.mode_change` | the source of truth moved (TEMPA-090): live pushed as a new branch of the config repo (`details.repo`, `branch`, `sha`, `base`, `files`), the repo's head imported as the managed config (`details.version`, `sha`, `previous_mode`), or `config_mode` switched (`details.mode`, `previous_mode`, `force`, `head`, `head_is_live`) | `api` / `mcp` |
| `config.pull_request` | a Git tenant's draft was pushed as a branch of its config repo (TEMPA-089; target the draft): `details.branch`, `sha`, `base`, `revision`, `repo`, `files`, and the pull request's `url` and `number` (GitHub App) or `compare_url`, or the GitHub `error` | `api` / `mcp` |
| `config.rejected` | a config failed validation (same details) | `webhook` / `catch-up` / `api` |
| `config.rollback` | an admin points live back to an earlier version, of any source | `api` / `mcp` |
| `config.gc` | an operator garbage-collected the tenant's config store (counts; TEMPA-078), in the tenant and the home tenant | `api` |
| `config.source_change` | the tenant's config source or pinned SSH host keys were set or cleared by a platform owner (`details`: kind, host or repo, branch, folder, auth type and the secret's name, never a value), or a first SSH connection pinned the server's host key (actor `tempa:sync`, `details.git_known_hosts: "pinned"`) (TEMPA-079) | `api` / `mcp` / `catch-up` |
| `config.sync` | a platform owner asked for a sync of the config source now (`details.kind`); what it publishes is a `config.publish` with the same actor (TEMPA-079) | `api` / `mcp` |
| `auth.login` | a person signs in to tempa-web, or switches to another of their tenants (TEMPA-066: recorded in the tenant entered, `details.signed_in_to` the sign-in's own tenant) | `web` |
| `device.login` | a CLI completes the device flow (TEMPA-011); recorded in the tenant confirmed on the page (`tempa login --tenant`: `details.requested_tenant`, TEMPA-113); older entries may carry `details.signed_in_to` (TEMPA-066, before #579) | `cli` |
| `device.revoke` | an admin revokes a device | `api` / `mcp` |
| `device.revoke_own` | a person revokes one of their own devices (TEMPA-277: **My devices** in tempa-web, or `revoke_my_device`; `target` the device, `details.user`, `details.device_name`) | `api` / `mcp` |
| `exception.request` | a developer asked for an exception from one of their own denied calls (TEMPA-278: **My decisions** or `request_exception`; `target` the request, `details.tool`, `details.policy_ids`, `details.request_node`; never the reason or the command) | `api` / `mcp` |
| `exception.draft` | an approver made a config draft with a policy exception from a request (`target` the request, `details.draft`, `details.node` where the exception goes, `details.waives`); the draft itself is a `config.draft_create` | `api` / `mcp` |
| `exception.decline` | an approver declined a request (`target` the request; the reason is kept with the request, not here) | `api` / `mcp` |
| `exception.withdraw` | the requester took back their open request | `api` / `mcp` |
| `notification.settings_change` | a person changed their own notification settings (TEMPA-279: **Notifications** in tempa-web's Me group, or `set_my_notifications`; `details` name each kind turned on (`true`), off (`false`) or back to the default (`null`), and `digest_day`; only written when something changed) | `api` / `mcp` |
| `role.change` | Entra group membership changed someone's roles (`details.added`, `details.removed`) | `api` |
| `kill_list.add`, `kill_list.remove` | an asset is withdrawn from, or returned to, every profile | `api` |
| `tenant.settings_change` | a platform owner changed the tenant's settings (TEMPA-052; `details.set` and `details.cleared` name the keys, never their values; a login policy change adds `details.login_policy`: `changed`, the policy keys that changed, and `now`, the policy as it is, which holds no secret, TEMPA-067; a publishing change adds `details.publish_approvals` and `details.config_pull_requests` as they now are, and `details.mcp_urls`, the endpoint names with a url override, never the urls, TEMPA-272) | `api` / `mcp` |
| `tenant.onboarding_change` | a platform owner hid the first-run checklist or brought it back (TEMPA-106; `details.dismissed`) | `api` / `mcp` |
| `account.link` | before TEMPA-212 only: a new login joined an existing account by its verified e-mail (TEMPA-060; `target` the account, `details.provider` the new login's provider, `details.linked_to` the account's providers) | `api` / `cli` |
| `account.login_added` | the signed-in person added a login to their account (TEMPA-212, *Add a login*; `target` the account, `details.provider`) | `api` |
| `account.login_removed` | the signed-in person removed one of their logins (TEMPA-212; `target` the account, `details.provider`) | `api` |
| `member.grant` | a role on a node was granted in Tempa, by an admin or by an accepted invite (TEMPA-064; `target` the person, `details.role`, `details.source: manual`, `details.invitation` when through an invite), or `platform_owner` to the person who created the organisation (`details.by_signup`, TEMPA-105) | `api` / `mcp` |
| `member.revoke` | an admin revoked a role granted in Tempa (`target` the person, `details.role`) | `api` / `mcp` |
| `member.invite` | an admin invited an e-mail address to a node (`target` the address, `details.role`, `details.invitation`, `details.delivery`: `mail` or `link`, `details.expires_at`, `details.replaces` when it replaced a pending invite). Never the token | `api` / `mcp` |
| `member.invite_accept` | an invite was accepted (`actor` the person who accepted, `target` the invited address, `details.via`: `token` (the link) or `verified_email` (at sign-in), `details.invited_by`) | `api` / `cli` |
| `member.invite_revoke` | an admin withdrew a pending invite (`target` the address, `details.invitation`) | `api` / `mcp` |
| `secret.set`, `secret.delete`, `secret.generate` | a platform owner stored or replaced (`details.replaced`), deleted, or generated (an SSH deploy key, `details.fingerprint`) a tenant secret (TEMPA-053; `target` and `details.name` the secret's name, never its value) | `api` / `mcp` |
| `domain.add`, `domain.remove` | a platform owner claimed or removed an e-mail domain (TEMPA-065; `target` the domain) | `api` / `mcp` |
| `domain.verify` | a domain's DNS TXT record was found and the domain became verified (`actor` who asked) | `api` / `mcp` |
| `domain.lapse` | a check no longer found a verified domain's record (or found none for 7 days of failed lookups): joining through it stops (`actor` the person who asked, or `tempa (domain recheck)`; `details.result`, `details.detail`) | `api` / `mcp` |
| `domain.policy_change` | a platform owner changed a domain's join policy or default node (`details.join_policy`, `details.default_node`) | `api` / `mcp` |
| `member.domain_join` | someone joined at sign-in through a verified domain with policy `join` (`actor` and `target` the person's provider-verified address, the node, `details.domain`, `details.role: developer`, `details.join_request`); followed by `member.grant` with `details.domain` | `api` / `cli` |
| `member.join_request` | someone asked to join through a verified domain with policy `approval` (as above) | `api` / `cli` |
| `member.join_approve`, `member.join_deny` | an admin decided a join request (`target` the person, `details.join_request`, `details.domain`); an approval is followed by `member.grant` with `details.join_request` | `api` / `mcp` |
| `tenant.create` | an operator created a tenant (TEMPA-055; in the new tenant and the operator's home tenant; `details` name, directories, initial platform owner), or a person through self-serve signup (TEMPA-105; `details.by_signup`, `details.plan`; in the home tenant with `actor` `signup` and `details.provider`, never the person) | `api` |
| `signup.allowance_change` | an operator changed how many organisations an account may create through self-serve signup (TEMPA-105; home tenant only; `target` the account's address, `details.tenants`, `details.accounts`) | `api` |
| `tenant.suspend`, `tenant.reactivate` | an operator suspended or reactivated a tenant (in both tenants; the suspension's `details.reason` only in the home tenant) | `api` |
| `tenant.export` | all of a tenant's data was exported, by an operator (both tenants, `details.by_operator`) or by its platform owner (the tenant only) | `api` |
| `tenant.delete` | an operator deleted a tenant (home tenant only: the tenant's own log is erased later by the purge job; `details.rows` counts per table) | `api` |
| `tenant.audit_purge` | the purge job erased a deleted tenant's audit log and its tenant row (home tenant only; actor `tempa:audit-purge`, `details.audit_rows`) | `api` |
| `telemetry.delete` | ClickHouse accepted the deletes of a deleted tenant's telemetry (home tenant only; `details.job`) | `api` |
| `telemetry.retention_purge` | the retention purge deleted the tenant's telemetry older than its retention (TEMPA-285; actor `tempa:retention-purge`, `details.tables`, `details.events_days`, `details.aggregates_days`) | `job` |
| `tenant.operator_settings_change` | an operator changed a tenant's operator-only settings (TEMPA-057; in both tenants; `details.set`, `details.cleared` and `details.values`: the Entra directory ids and rate limits, which are no secrets) | `api` / `mcp` |
| `mcp.client_register` | an MCP client registered itself with Tempa's OAuth (TEMPA-092; home tenant only, nobody is signed in: `actor` `anonymous`, `target` the client id, `details.client_name`, `details.redirect_uris`, `details.software_id`) | `mcp` |
| `mcp.authorize` | a person allowed an MCP client on the consent page (`actor` the person, `target` the client id, `details.client_name`, `details.scope`, `details.redirect_host`, `details.provider`, `details.grant`); never the code | `mcp` |
| `mcp.token_revoke` | an MCP connection ended (`target` the client id, `details.grant`, `details.user`, `details.reason`: `revoked by the client` (RFC 7009, `actor` `client:<id>`), `refresh token reused` or `authorization code reused`, or `disconnected by the person` from *Connected apps* or `disconnect_mcp_connection`, actor the person, or `disconnected by a platform owner` from *Settings → Connected apps* or `disconnect_tenant_mcp_connection`, actor the platform owner) | `api` / `mcp` |
| `mcp.tenant_switch` | an MCP connection moved to another of the person's tenants (TEMPA-093; in both tenants; `target` the client id, `details.from`, `details.to`, `details.grant`, `details.previous_grant`) | `mcp` |
| `mcp.sign_in_connect` | a person signed in to a per-user MCP server (TEMPA-283; `target` the endpoint, `details.endpoint`, `details.origin`, `details.scope`, `details.flow`: `web` or `device`; never a token) | `web` |
| `mcp.sign_in_disconnect` | a person's sign-in to a per-user MCP server ended (`details.reason`: `disconnected`, or `<e-mail> left the tenant` when their last role went; `details.revoked_at_server`) | `api` / `mcp` |
| `mcp.sign_in_refresh_failed` | the server refused to renew a person's sign-in; it needs a reconnect (`details.reason`: the OAuth error) | `api` |
| `tenant.plan_change` | a tenant was put on another plan of the catalogue (TEMPA-071; by an operator: in the tenant and the home tenant; by its partner: in the client and the partner tenant; by billing following its Stripe subscription (TEMPA-073): in the tenant, `details.by` `billing`, `details.subscription`, `details.status`; `details.plan` as `from`/`to`, `details.assigned`, `details.catalogue_version`, `details.by`, `details.partner`) | `api` |
| `billing.customer` | the tenant got its Stripe customer on its first checkout (TEMPA-073; `target` the customer id) | `api` / `mcp` |
| `billing.checkout` | a platform owner started a Stripe Checkout (TEMPA-073; `target` the checkout session id, `details.plan`, `details.interval`, `details.seats`, `details.tax`); nothing is billed until it is paid | `api` / `mcp` |
| `billing.portal` | a platform owner opened the Stripe customer portal (TEMPA-073; `target` the customer id) | `api` / `mcp` |
| `billing.subscription` | tempa-api took over a change of the tenant's Stripe subscription (TEMPA-073; `target` the subscription id, `details.status` as `from`/`to`, `details.plan`, `details.interval`, `details.seats`, `details.cancel_at_period_end`) | `api` / `mcp` |
| `billing.seats` | a month's seats were reported to Stripe (TEMPA-073; `actor` `billing:stripe`, `target` the subscription id, `details.month`, `details.active_developers`, `details.quantity`) | `api` |
| `billing.webhook` | a Stripe webhook event was processed for the tenant (TEMPA-077; `actor` `billing:stripe`, `target` the event id, `details.type`, `details.outcome`, `details.object`) | `api` |
| `billing.dunning` | the tenant's dunning state changed (TEMPA-077; `details.state` as `from`/`to`, `details.why`); a suspension after non-payment is also `tenant.suspend` with `details.by` `billing` in the tenant and the home tenant | `api` |
| `billing.change` | a plan change of the subscription (TEMPA-074; `details.kind` `upgrade` or `downgrade`, `details.plan`, `details.interval`, `details.effective` (`now` or the period end), `details.over` the keys a downgrade would be over); the job's application of a downgrade has `actor` `billing:stripe` | `api` / `mcp` |
| `billing.change_withdraw` | a waiting downgrade was withdrawn (TEMPA-074; `details.plan`, `details.interval`) | `api` / `mcp` |
| `billing.cancel`, `billing.resume` | the subscription was cancelled at the period end, or kept (TEMPA-074; `details.ends`) | `api` / `mcp` |
| `billing.seat_run` | an operator ran the seat job by hand (TEMPA-073; the home tenant; `target` the tenant or null for all, `details.month`, `details.outcomes` counted) | `api` / `mcp` |
| `tenant.partner_change` | an operator made a tenant a partner (or standard again), attached it to a partner or detached it (TEMPA-168; in the tenant, its old and new partner and the home tenant; `details.kind` and `details.partner_id` as `from`/`to`, `details.ended_partner_roles`) | `api` / `mcp` |
| `partner.client_create` | a partner admin created a client tenant (TEMPA-168; in the client and the partner; `details` name, partner, initial platform owner, requested directories) | `api` / `mcp` |
| `partner.client_suspend`, `partner.client_reactivate` | a partner suspended or reactivated one of its clients (both tenants) | `api` / `mcp` |
| `partner.client_billing` | a partner billed one of its clients to itself (wholesale) or to the client (TEMPA-170; both tenants; `details.billed_to` as `from`/`to`, `details.partner`) | `api` / `mcp` |
| `partner.client_branding` | a partner set or removed its client's branding (#676; both tenants; `details.display_name`, `details.accent`, `details.accent_2`, `details.images` as `set`/`removed` per image, `details.created`, or `details.removed`; never an image's bytes) | `api` / `mcp` |
| `partner.client_export` | a partner exported one of its clients (both tenants) | `api` / `mcp` |
| `partner.access_grant` | a partner gave one of its own people a role in a client (both tenants; `target` the person, `details.role`, the node, `details.partner` in the client, `details.client` in the partner) | `api` / `mcp` |
| `partner.access_revoke` | a partner role in a client ended (both tenants; `details.by`: `partner`, `client` (the client's admin revoked it) or `operator` (the client was detached)) | `api` / `mcp` |
| `partner.person_revoke` | a partner revoked one of its people in every client (TEMPA-291; one entry in each client it touched with `details.partner` and the counts `roles`, `devices`, `mcp_connections`, `kept_client_roles`, and one in the partner with `details.person` and those counts per client; each role is also `partner.access_revoke` with `details.everywhere`) | `api` / `mcp` |
| `partner.directory_request` | a partner asked for an Entra directory for a client (both tenants; `target` the directory) | `api` / `mcp` |
| `partner.directory_approve`, `partner.directory_deny` | an operator decided a directory request (the client, the partner and the home tenant; `details.reason` on a denial) | `api` / `mcp` |
| `tenant.support_view` | an operator read the tenant's support view (TEMPA-057; in both tenants; `details.view`: `overview` or `effective_profile` with `details.node` and `details.user` when given) | `api` / `mcp` |
| `operator.search` | an operator searched tenants, people and devices across the installation (TEMPA-282; the operator's home tenant only; `target` null, `details.query`, `details.found` counted per kind, `details.truncated`) | `api` / `mcp` |
| `incident.create`, `incident.update` | an operator opened or updated a status page incident (TEMPA-131; the operator's home tenant; `target` the incident id, `details.title`, `details.severity`, `details.status`, `details.components`) | `api` / `mcp` |
| `incident.notification_draft` | an operator drafted an incident's customer e-mail, which Tempa never sends (TEMPA-131; home tenant; `details.recipients` is a count, never the addresses; `details.sent` is always false) | `api` / `mcp` |
| `evidence.report` | a platform owner or an auditor of the whole tenant (TEMPA-288) made the evidence report on AI use and governance (TEMPA-134; `target` the tenant, `details.from`, `details.to`; the evidence module's documentation) | `api` / `mcp` |
| `evidence.dpia_starter` | a platform owner or an auditor of the whole tenant downloaded the DPIA starter (TEMPA-293; `target` the tenant, `details.format`, `details.version`; the evidence module's documentation) | `api` / `mcp` |
| `decision_trail.capture` | a device stored a segment of a pull request's decision trail (#678; `target` the trail id, `details.repo`, `details.pr_number`, `details.seq`, `details.trigger`, `details.size_bytes`, `details.redactions`, `details.session_id`; never transcript text; [telemetry.md](telemetry.md#decision-trail-678)) | `api` |
| `decision_trail.read` | an auditor or platform owner of the whole tenant read decision trails (#678; `details.what`: `list` with its filters and count, `detail`, or `content` with the format; `target` the trail id, null for a list) | `api` / `mcp` |
| `decision_trail.purge` | the retention purge deleted decision trails whose last segment is older than the tenant's `decision_trail_retention_days` (#678; `actor` `tempa:decision-trail-purge`, channel `job`; `details.retention_days`, `details.trails` with id, repo and pull request) | `job` |
| `usage.meter` | an operator metered a range of days again (TEMPA-072; the operator's home tenant; `target` the tenant or null for all, `details.from`, `details.to`, `details.tenants`, `details.failed`) | `api` / `mcp` |
| `library.publish` | an operator published a library pack version (TEMPA-117; the operator's home tenant), or a partner admin a version of the partner's own pack (TEMPA-169; the partner tenant; `target` `<pack>@<version>`, `details.pack`, `details.version`, `details.bundle`, `details.files`, `details.visibility`, `details.publisher`) | `api` |
| `library.yank` | an operator (home tenant) or a partner admin (its own pack, the partner tenant, TEMPA-169) yanked a library pack version: it stays readable and is no longer installable (TEMPA-117; `target` `<pack>@<version>`, `details.reason`) | `api` / `mcp` |
| `library.visibility` | an operator, or a partner admin for its own pack (TEMPA-169), changed a library pack's visibility (TEMPA-117; `target` the pack, `details.from`, `details.to`) | `api` |
| `library.subscribe` | the tenant subscribed to a library pack on a node: a draft adds it (TEMPA-118; `target` `<pack>@<version>`, `details.node`, `details.draft`, `details.adopt_defaults`, `details.proposals`; `details.initial_setup` and `details.partner` for a new client's initial setup, TEMPA-169) | `api` / `mcp` |
| `library.unsubscribe` | the tenant unsubscribed from a library pack: a draft removes it, or a pending subscription ended (`details.draft` when a draft was made) | `api` / `mcp` |
| `library.proposals` | update proposals for a subscription were switched on or off (TEMPA-098; target the subscription; `details.pack`, `details.node`, `details.proposals`) | `api` / `mcp` |
| `library.propose` | a newer version of a subscribed pack became an update proposal, a draft that is never published by Tempa (`details.from`, `details.to`, `details.draft`; actor `tempa:library`, channel `library`, for the periodic job and a new version; else the person) | `api` / `mcp` / `library` |
| `partner.content_settings` | a partner admin changed the partner's default packs for new clients, `auto_publish_initial` or its forbidden words (TEMPA-169; the partner tenant; `details.from`, `details.to`) | `api` / `mcp` |
| `partner.pack_propose` | a partner admin proposed a version of the partner's pack to several clients (TEMPA-281; the partner tenant; `target` `<pack>@<version>`, `details.pack`, `details.version`, `details.clients` the status per client: `proposed`, `draft_open`, `published` or `failed`; each draft is also `library.propose` in its client) | `api` / `mcp` |
| `partner.client_setup` | a new client got its initial setup with the partner's default packs (TEMPA-169; the client and the partner; `details.packs`, `details.skipped`, `details.published`) | `api` / `mcp` |
| `audit.export` | a platform owner exported a page of the audit log (TEMPA-133; `target` the tenant, `details.format`, `filters` (the names of the filters used, never their values), `after`, `rows`, `first`, `last`), or an audit reader exported the entries a filter matches in their scope (TEMPA-275; the same details with `kind: entries`, `filters` may name `node`) | `api` / `mcp` |
| `audit.forwarding_change` | a platform owner set, changed or removed where the audit log is forwarded (TEMPA-133; `details.op` `create`, `update` or `remove`, `kind`, `host` (never the URL's path), `secret` (the secret's name), `enabled`, `start`) | `api` / `mcp` |

Policy decisions are not stored row by row here; they go to telemetry (`policy.decision` events) and the
audit trail keeps the config versions that produced them.

## Reading it

`GET /v1/audit` returns the newest entries first, filtered by `action` (repeatable: any of them), `actor`,
`target`, `node` (that node's subtree), `from`, `to`, with paging through `before` and `limit`, and `total`: how
many entries match the filters on every page together, counted on the server. It needs `audit.read`
(`auditor`, `node_admin`, `platform_owner`): entries are limited to the caller's subtrees, and tenant-wide
entries (no node) need a role on the tenant itself. A `node` outside them is a 403. MCP `get_audit`.

Everything below that needs only `audit.read` stays inside the same scope (TEMPA-275):

| Endpoint | What | MCP |
|----------|------|-----|
| `GET /v1/audit/actors?limit=` | who acted in the caller's scope (people and services), most recently active first, at most `limit` (default 200): the actor filter's suggestions. Only actors of entries the caller may read | `list_audit_actors` |
| `GET /v1/audit/verify?first=&last=` | recomputes the chain from entry `first` to entry `last` (ids), linked to the entry before `first`: `ok`, `checked`, `broken_at`, `reason`. The tenant has one chain, so every row in between counts, also rows outside the caller's scope; a broken row outside it is reported as `outside_scope: true` without its id. 400 when `first` is after `last` | `verify_audit_range` |
| `GET /v1/audit/export` | the entries the same filters match (the `node` too), oldest first, streamed (read on the server 500 rows at a time): `format` `csv` (default), `json` (`{tenant, rows, next_after, entries}`) or `jsonl`, every row as in the [export](#export-tempa-133) with its hashes. `after` and `limit` (optional; all rows when absent) page it; headers `X-Tempa-Rows` and `X-Tempa-Next-After`. Recorded as `audit.export` with `details.kind: entries` before the first row, so the export is never part of its own file | `export_audit_entries` |

tempa-web's Audit log page uses all of them: grouped actions, actor suggestions, the total, "Chain verified" for
the entries shown and the download of the filtered entries as CSV or JSON.

`GET /v1/tenant/audit/verify` recomputes the tenant's own chain now (`audit.read` on the tenant node; MCP
`verify_audit_log`): `ok`, `checked`, and for a broken chain `broken_at` and `reason`, with the chain `head`.

## Export (TEMPA-133)

`GET /v1/tenant/audit/export` gives the tenant's whole log, oldest first, in the order of the chain, for its
platform owners (`tenant.export` on the tenant node; tempa-web's Audit log page, *Export*; MCP
`export_audit_log`). It is the tenant's own log only (row-level security), never another tenant's.

| Parameter | Meaning |
|-----------|---------|
| `format` | `jsonl` (default: one JSON object per line), `csv` (a header row; `details` as its canonical JSON; an empty `target` or `node_path` cell is null) or `json` (`{tenant, entries, next_after, head}`, for MCP) |
| `action` (repeatable), `actor`, `target`, `from`, `to` | the same filters as `GET /v1/audit`; a filtered export leaves gaps in the chain |
| `after`, `limit` | paging: rows with a higher id, at most `limit` (1 to 5000, default 1000) |

Headers: `X-Tempa-Next-After` (the `after` of the next page, when the page is full), `X-Tempa-Chain-Head`
(`<id>:<hash>` of the newest row when the page was read). Every export is itself an entry (`audit.export`),
recorded after the page is read, so it is the first row of the next page and the chain runs through it.

**The fields.** Each row is exactly what the log holds, nothing more: `id`, `tenant_id`, `at` (UTC, ISO 8601),
`actor` (an e-mail address, a service such as `tempa:sync`, or `anonymous`), `action`, `target`, `node_path`
(the node as an ltree path, or null for tenant-wide entries), `channel`, `details` (per action, the table above;
never a secret or a token), `prev_hash` and `hash`. The actors and some targets are personal data: treat an export
like the log itself (GDPR: it is the tenant's data, under its own retention).

### Verifying an export

Anyone can check a file without Tempa: `hash = sha256(prev_hash + canonical)`, where `canonical` is the JSON of
the eight fields `tenant_id`, `at`, `actor`, `action`, `target`, `node_path`, `channel`, `details` with sorted keys,
no spaces (`,` and `:`) and UTF-8 as is (Python's `json.dumps(..., sort_keys=True, separators=(",", ":"),
ensure_ascii=False)`). In an unfiltered export each row's `prev_hash` is the previous row's `hash`, back to 64 zeros
in the first page.

```
tempa audit verify tempa-audit-acme-0.jsonl                 # every row's hash, and the links between rows
tempa audit verify all-pages.jsonl --strict --head 412:9f…  # complete from the start, up to the chain head
```

`--strict` refuses gaps and a first row that is not the start of the chain; `--head` takes the export's
`X-Tempa-Chain-Head`, so a file that stops early is refused. Exit 0 intact, 1 broken (with the row), 2 usage.
The CLI (`client/src/audit/verify.ts`) and tempa-api (`tempa_api/audit/export.py`) check the same fixture in their
tests, so the two canonical forms cannot drift.

## Forwarding (TEMPA-133)

A tenant can have its audit log delivered to its SIEM as it is written. Off until a platform owner sets a
destination (`tenant.settings` on the tenant node): `GET`, `PUT` and `DELETE /v1/tenant/audit/forwarding`, MCP
`get_audit_forwarding`, `set_audit_forwarding`, `remove_audit_forwarding`, or in tempa-web under Settings, Audit
forwarding ([web.md](web.md#pages)), which also stores the secret and never shows it again.

```json
PUT /v1/tenant/audit/forwarding
{"kind": "webhook", "url": "https://siem.example.com/tempa", "enabled": true, "start": "now"}
```

| Kind | Request | Secret (tenant secret store, set it first) |
|------|---------|----------------------------------------------|
| `webhook` | `POST` JSON `{"source": "tempa", "tenant": "<id>", "events": [<row>, ...]}`, each event a row as in the export; `Tempa-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<body>">` | `audit_webhook_secret` (at least 16 characters) |
| `otlp` | OTLP/HTTP JSON logs to the full logs URL (`https://…/v1/logs`): resource `service.name=tempa`, `tempa.tenant`; one log record per row, `eventName` and body the action, every field as a `tempa.audit.<field>` attribute (`details` as canonical JSON) | `audit_otlp_credential`: the headers to send (`Authorization`, `X-API-Key`, …) |

- **At least once.** Rows go in chain order, at most 100 per request. The position (`cursor`) moves only when the
  destination answers 2xx; anything else, or no answer within 10 seconds, keeps it and waits 30 seconds,
  doubling to at most an hour, before the same rows go again. Receivers dedupe on each event's `hash` (unique);
  the request's `Idempotency-Key` is the SHA-256 of its rows' hashes, the same on every retry of a batch.
- **Where it starts.** `start: now` (the default for a new destination) begins with the next entry, which is the
  `audit.forwarding_change` that set it; `beginning` sends the whole log. Without `start` a change keeps the
  position. Every change resets the backoff.
- **The destination is checked.** `https://` on port 443 (tempa-api's egress allows no other), no credentials,
  query or fragment in the URL (they go in the secret), a public host name or address; at every delivery every
  address the name resolves to must be public, and the request goes to the checked address with the name kept for
  TLS. No redirects are followed. These are the Git source's SSRF rules (TEMPA-079).
- **What it shows.** `GET` returns the destination, `pending` (rows not acknowledged), `failures`, `last_error` (a
  status or the refused rule, never a response body or a secret), `last_success_at` and `next_attempt_at`.
- **The job.** Every `TEMPA_AUDIT_FORWARD_SECONDS` (default 60; 0 turns it off) tempa-api lists the tenants
  whose destination is due and delivers each in a session bound to it. Replicas may overlap: a tenant's
  destination row is locked while a batch is out (`SKIP LOCKED`), so two replicas never send the same batch at
  the same time.
- Nothing beyond the log: the events are the rows as they are, with the personal data the log already holds.
