# Identity and access

## Admin side: Microsoft Entra ID

tempa-web signs people in with Entra ID (OIDC, authorization code flow) and calls tempa-api with the user's
access token. tempa-api checks every token itself: signature against the tenant's JWKS, issuer (v1 or v2),
audience, expiry and the Entra tenant id. With Microsoft sign-in for any organisation on
(`TEMPA_ENTRA_MULTI_TENANT`), tokens of every work or school directory are accepted, each checked against its
own directory ([Microsoft for any organisation](#microsoft-for-any-organisation-tempa-061)).

### App registrations

One app registration for tempa-api and one for tempa-web, in the Devleaps Entra tenant:

| Registration | Settings |
|--------------|----------|
| `tempa-api` | Expose an API with app id URI `api://tempa` and a scope `access_as_user`. Token configuration: add the **groups** claim (security groups, as object ids) to access tokens. |
| `tempa-web` | Web platform, redirect URI `https://tempa.devleaps.nl/api/auth/callback`. API permission: `tempa-api` / `access_as_user`. Client secret in the secret store. |

Users in more than 200 groups get a groups overage claim instead of the list; Tempa then sees no groups. If
that happens, restrict the claim to groups assigned to the app (Token configuration → groups → "Groups
assigned to the application").

### tempa-api settings

| Variable | Value |
|----------|-------|
| `TEMPA_TENANT_ID` | The **home tenant**, `devleaps` (see [Tenants](#tenants-which-tenant-a-request-works-in)) |
| `TEMPA_ENTRA_TENANT_ID` | The installation's own Entra directory (tenant) id; its sign-ins belong to the home tenant |
| `TEMPA_ENTRA_AUDIENCES` | JSON list of accepted audiences, for example `["api://tempa", "<tempa-api client id>"]` |
| `TEMPA_ENTRA_MULTI_TENANT` | `true`: Microsoft sign-in for any organisation ([below](#microsoft-for-any-organisation-tempa-061)); default `false`, only `TEMPA_ENTRA_TENANT_ID` |
| `TEMPA_BOOTSTRAP_ADMINS` | JSON list of e-mail addresses that are `platform_owner` of the home tenant before a config with Entra groups is live, while the home tenant stores no `bootstrap_admins` of its own ([config.md](config.md#tenant-settings)); honoured only for an Entra sign-in through `TEMPA_ENTRA_TENANT_ID` ([Tenants](#tenants-which-tenant-a-request-works-in)) |
| `TEMPA_MAIL_TRANSPORT` | How invites and sign-in links are mailed ([Outgoing mail](#outgoing-mail)): `none` (default: the inviting admin gets the link to share), `console` (development: the mail goes to the API log), `smtp` (a relay) or `graph` (Microsoft Graph, what Devleaps uses) |
| `TEMPA_MAIL_FROM` | Sender of outgoing mail, default `Tempa <no-reply@tempa.devleaps.nl>`; with `graph` required and the sender mailbox's address |
| `TEMPA_INVITATION_TTL_DAYS` | How long an invite link works, default 7 (1 to 30) |
| `TEMPA_WEB_URL` | tempa-web's public URL; invite links are `<TEMPA_WEB_URL>/invite/<token>` |
| `TEMPA_OPERATORS` | JSON list of e-mail addresses of the installation's operators ([Installation operators](#installation-operators-tempa-055)); empty: nobody can use `/v1/operator` |
| `TEMPA_OPERATOR_MFA` | operators must prove MFA ([Operators prove MFA](#operators-prove-mfa-tempa-173)); unset: on for the production hosts, off elsewhere |
| `TEMPA_OPERATOR_STEP_UP_AUTH_CONTEXT` | an Entra authentication context id (`c1` to `c25`) that deleting and exporting a tenant also need; unset: proven MFA is enough |
| `TEMPA_GOOGLE_CLIENT_ID`, `TEMPA_GOOGLE_CLIENT_SECRET` | Google sign-in ([Google and GitHub](#google-and-github-tempa-062)); both or neither, the secret from the vault |
| `TEMPA_GITHUB_CLIENT_ID`, `TEMPA_GITHUB_CLIENT_SECRET` | GitHub sign-in; both or neither, the secret from the vault |
| `TEMPA_USER_TOKEN_TTL_SECONDS`, `TEMPA_USER_SESSION_HOURS` | lifetime of a Tempa user access token (3600) and of a Google, GitHub or e-mail sign-in (12) in a tenant without a [login policy](#login-policy-tempa-067) |
| `TEMPA_REFRESH_GRACE_SECONDS` | how long after a refresh the token it replaced still gets valid tokens instead of counting as reuse (20; 0 to 60, 0 turns it off): the CLI's refresh tokens and the web sign-ins' ([Refresh grace window](#refresh-grace-window)) |
| `TEMPA_ENTRA_MFA_AUTH_CONTEXTS` | JSON list of Conditional Access authentication context ids (`["c1"]`) whose policy requires MFA: an Entra token whose `acrs` names one proves MFA for a tenant that requires it ([Login policy](#login-policy-tempa-067)); default `[]` |

## Tenants: which tenant a request works in

One installation can hold several Tempa tenants (TEMPA-E4). Every request works in the tenant of its caller,
never in one from the environment:

- **Device tokens** (the CLI) carry the tenant as `tid`. tempa-api looks the device up inside that tenant, so a
  token whose `tid` is not the tenant of the device's user finds no device and is refused with 401
  (*"unknown device"*); the user's tenant is checked against `tid` once more after the lookup.
- **Entra sign-ins** (tempa-web, admin tools, the device verification page) are mapped to a tenant by the Entra
  directory they come from (the token's `tid`), in `api/tempa_api/tenancy.py`, the one place that decides it:
  - the installation's own directory (`TEMPA_ENTRA_TENANT_ID`) belongs to the home tenant;
  - another tenant claims a directory by listing it in its platform settings in the database
    (`tenants.platform_settings = {"entra_tenant_ids": ["<directory id>"]}`, TEMPA-052; a config publish
    never touches them). Only the installation's operator assigns directories: a tenant's platform owner can
    read them (`GET /v1/tenant/settings`) but not change them, because claiming a directory routes its
    sign-ins into the tenant;
  - a directory that two tenants claim gets **403** (*"Your Entra directory … is not connected to a Tempa
    tenant on this installation."*) and no user is created: a misconfiguration, never guessed;
  - a directory no tenant claims (only possible with Microsoft sign-in for any organisation on) enters a
    tenant like a Google or GitHub login: an invite, the person's memberships or a verified domain, without
    its groups; with none of them **403** (*"… You are not part of a Tempa organisation yet …"*) and nothing
    is created ([Microsoft for any organisation](#microsoft-for-any-organisation-tempa-061)).

  Without `TEMPA_ENTRA_MULTI_TENANT` tempa-api only accepts tokens from its own directory.
- **Google and GitHub sign-ins** have no directory: the tenant is chosen when the person signs in (a requested
  tenant or invite, their memberships, or a verified domain that lets them join; never a new tenant), and
  tempa-api's own user access token then carries it as `tid`, checked like a device token's ([Google and
  GitHub](#google-and-github-tempa-062)).
- **MCP access tokens** (TEMPA-092) carry the tenant chosen at the MCP sign-in as `tid`, checked like a device
  token's, and only on `/mcp` ([MCP OAuth](#mcp-oauth-tempa-092)).

The **home tenant** (`TEMPA_TENANT_ID`, `devleaps`) is the tenant the installation's own Entra directory, the
env-configured config repo (`TEMPA_CONFIG_REPO`, [config.md](config.md)) and the demo ([demo.md](demo.md))
belong to. Bootstrap admins are a tenant setting (`bootstrap_admins`, [config.md](config.md#tenant-settings)):
a user signed in to a tenant whose e-mail is in that tenant's list is its `platform_owner`. Only the home
tenant falls back to `TEMPA_BOOTSTRAP_ADMINS` while it stores none, so the variable never reaches another
tenant; a stored list (even an empty one) replaces it. Bootstrap admins follow the operators' rule
([Installation operators](#installation-operators-tempa-055), `tenancy.bootstrap_applies`): the binding is
only given to an **interactive Entra sign-in into the tenant its directory maps to**, and for the home tenant
only through the installation's own directory (`TEMPA_ENTRA_TENANT_ID`): those directories issue the tenant's
addresses. Never to a Google or GitHub sign-in (an address there proves nothing about who the tenant trusts,
TEMPA-062), a CLI device token, a request switched into another tenant (`X-Tempa-Tenant`), or a sign-in
through a second directory the home tenant claims. Such a person still gets every role granted to them in
Tempa or through Entra groups. No handler or service reads `TEMPA_TENANT_ID` otherwise; a test
(`api/tests/test_tenancy.py`) keeps it that way.

**A single-tenant installation** (TEMPA-322, `TEMPA_MODE=single`, the default without the `cloud` module;
TEMPA-059's dedicated installation, [operations/dedicated.md](operations/dedicated.md)) is pinned to one
tenant, its home tenant. Every
request resolves to it: `auth.deps.authenticate` answers **403** (*"This Tempa installation is dedicated to
tenant …"*) for a request that names another tenant (`X-Tempa-Tenant`, an invite), before anything is looked
up, and for a login that belongs to another tenant (a device, user, MCP or config token of another tenant, an
Entra directory another tenant claims), before a user is created or synced there; `tempa login --tenant
<other>` is refused at the device code. `GET /v1/me/tenants` lists the pinned tenant only. Signup, tenant
creation and partner tenants are off (404).

An Entra identity is the object id within its directory, so the same person signing in from two directories
is two identities, two accounts and two users, one per tenant (an Entra e-mail links accounts only when it
counts as verified, see [Accounts and identities](#accounts-identities-and-memberships)).

### Row-level security: the database keeps tenants apart

Every query filters on the caller's tenant, and Postgres row-level security (RLS, TEMPA-051) enforces it again
underneath: a query that forgets its filter still sees and changes only the caller's tenant. Code in
`api/tempa_api/db/rls.py`, policies in migration `0005` (and `0009` for `invitations`).

- **Tenant context.** Each table holding tenant data has a policy that shows a transaction only the rows of
  `current_setting('tempa.tenant_id')` (members, devices, refresh tokens, assignments and profiles have no
  tenant column; they are visible when their parent user, node, device or config version is). The setting is
  transaction-local. The auth dependency (`get_principal`) calls `bind_tenant(session, tenant)` as soon as it
  knows the caller's tenant (for a device token: from its verified `tid`, before the device lookup; for an
  Entra sign-in: right after the directory mapping). From then on a SQLAlchemy `after_begin` hook sets the
  tenant at the start of every transaction of that request, so no code path can forget it. A session works for
  one tenant only: binding it to another raises.
- **Fail closed.** A transaction without a tenant sees no tenant rows and every insert is refused (*"new row
  violates row-level security policy"*); updates and deletes change nothing.
- **System context.** `system_context(session, "<reason>")` is the only way to set `tempa.system = on`, which
  the policies honour: every tenant's rows for the duration of the block, then the previous context again. It
  is for trusted work before the tenant is known, and its call sites are listed (and reviewed) in
  `api/tests/test_rls.py`:

  | Where | Why |
  |-------|-----|
  | `tenancy.tenant_for_entra` | which tenant claims an Entra directory (reads every tenant's platform settings) |
  | `services/tenant_settings.py` `config_sources` | every tenant's config source: the webhook routes a push by repo, the catch-up runs per tenant, and a repo may be one tenant's only (read as plain rows, nothing stays in the session) |
  | `services/accounts.py` `sign_in` | finds or creates the login's identity and account, which are global (see [Accounts and identities](#accounts-identities-and-memberships)) |
  | `routes/device.py` `device_code`, `device_submit`, `_next_step`, `device_callback`, `approve_authorization`, `confirm_device`, `_device_code_grant` | a device authorization has no tenant until someone signs in (code, verification page, polling, sign-in, confirmation) |
  | `routes/device.py` `pending_authorization` | the device authorization a Google or GitHub sign-in on the device page is for (TEMPA-062) |
  | `services/accounts.py` `account_of` | a Google or GitHub login's own account (its identity; or whether its verified address already belongs to an account, which refuses it, TEMPA-212) before the tenant is chosen (TEMPA-062) |
  | `services/accounts.py` `logins_of`, `add_login`, `remove_login`, `directory_managed` | the signed-in person's own logins (identities are global) and whether their account holds Entra-group roles in some tenant (TEMPA-212) |
  | `services/domains.py` `tenant_for_domain` | the one tenant that verified a Google or GitHub login's e-mail domain and lets people join (a tenant id only, TEMPA-062) |
  | `services/domains.py` `verified_anywhere` | whether some tenant verified an Entra e-mail's domain, for the [`xms_edov` rule](#verified-e-mail-for-entra-xms_edov) (yes or no only, TEMPA-061) |
  | `routes/device.py` `_refresh_grant` | the refresh token is all the caller presents; the tenant follows from its device's user |
  | `services/mcp_oauth.py` `register_client`, `find_client`, `_touch_client` | MCP OAuth (TEMPA-092): registered clients are global, system-only rows |
  | `services/mcp_oauth.py` `redeem_code`, `refresh`, `revoke` | an MCP authorization code or refresh token is all the client presents; the session is then bound to its grant's tenant |
  | `services/mcp_oauth.py` `list_clients` | operators: the registered clients with connection counts (no people) |
  | `audit/__main__.py` | `python -m tempa_api.audit verify` checks every tenant's chain |
  | `services/lifecycle.py` `purge_deleted_tenants` | the audit purge job (TEMPA-227), as the schema owner |
  | `secret_store/__main__.py` | `python -m tempa_api.secret_store status\|rewrap`: counts per KEK id and the re-wrap after a KEK rotation (TEMPA-053; never prints names or values) |
  | `devtools.py` | `seed` (development and tests only) |
  | `migrations/env.py` | migrations rewrite data across tenants |

  After authentication each of these switches to the tenant context (`bind_tenant`) for the rest of the
  request. Trusted jobs that work for one known tenant use the tenant context, not the system context: the
  config webhook ingest and catch-up bind the tenant whose config source it is (TEMPA-052), and the demo
  routes bind the home tenant.
- **Audit log.** Each tenant has its own hash chain (a tenant's chain check never needs another tenant's rows);
  see [operations.md](operations.md#audit-log-verification).

**Empty results or *"row-level security"* errors** almost always mean a session without a tenant: a new code
path that uses the database before `get_principal` ran, outside a request (a background task opens its own
session), or work that must happen before the tenant is known. Bind the tenant (`bind_tenant`) when the tenant
is known; use `system_context` only for authentication-like lookups, add the call site to
`tests/test_rls.py`, and say why in the review. To inspect a transaction, `SELECT
current_setting('tempa.tenant_id', true), current_setting('tempa.system', true)`. `GET /v1/operator/health` (and `/readyz` with `TEMPA_READYZ_DETAILS`, TEMPA-232) reports
`"rls": "enforced"`, or `"bypassed"` when tempa-api connects as a superuser or a `BYPASSRLS` role, for which
Postgres skips every policy, and `"db_role": "app"`, or `"owner"` when tempa-api connects as the schema owner,
which could switch the policies off (TEMPA-172, [operations.md](operations.md#database-roles-tempa-172)).

### Suspended tenants

A tenant is `active`, `suspended` or `deleting` (`tenants.status`, TEMPA-055). For a tenant that is not active,
every authenticated request answers **403** *"This Tempa organisation is suspended. Ask your Tempa
administrator."* (or *"… is being deleted."*): device tokens, Entra sign-ins (tempa-web, admin tools), the
Tempa MCP server's tools, `POST /v1/mcp/session` and the telemetry token. The device verification page refuses
sign-ins into it (the authorization stays pending), the token endpoint refuses its device codes and refresh
tokens with 403 `access_denied` (not 401: the CLI keeps its login), ingest refuses its telemetry, and its config
source is not synced. Nothing is deleted: reactivation restores everything at once (ingest within 30 seconds on
other replicas). The CLI never blocks a developer on it: the hook takes the cached profile's offline rules with
the reason *"Tempa organisation suspended"*, and `tempa status` and `tempa doctor` say so
([hooks.md](hooks.md#suspended-organisation)). Operators suspend and reactivate tenants
([operations.md](operations.md#tenant-lifecycle-tempa-055)); the home tenant cannot be suspended.

## Installation operators (TEMPA-055)

Operators are the people who run the installation (Devleaps): they create, suspend, reactivate, export and
delete tenants through `/v1/operator/...`. Being an operator is an installation-level flag on the principal,
not a role in a tenant: it grants nothing inside any tenant, and a tenant's `platform_owner` is no operator.

- **Who**: the e-mail addresses in `TEMPA_OPERATORS`, compared case-insensitively, and only for an **Entra
  sign-in to the home tenant through the installation's own directory** (`TEMPA_ENTRA_TENANT_ID`), the rule of
  the bootstrap admins (TEMPA-050): that directory is Devleaps', so its e-mail addresses are ones Devleaps gave
  out (`tenancy.is_operator`).
- **Not**: the same address signed in from another directory (another tenant's, or a second directory the home
  tenant claims, which could hand out any address), a CLI device token (long-lived and on a laptop; operator
  work needs an interactive sign-in), or a demo or devtools user. All of them get 403 on `/v1/operator/...`,
  like everyone else.
- **Audited** in the operator's home tenant and in the target tenant (`tenant.create`, `tenant.suspend`,
  `tenant.reactivate`, `tenant.export`, `tenant.operator_settings_change`, `tenant.support_view`;
  `tenant.delete` and `telemetry.delete` in the home tenant only, see [audit.md](audit.md)).
- **Database access**: the operator's request is bound to the home tenant. Work on the target tenant runs in a
  system context with its own reason per action (`operator: create a tenant`, `operator: change a tenant's
  status`, `operator: delete a tenant`, `operator: change a tenant's operator settings`, ...; listed in
  `tests/test_rls.py`); the tenant list's counts are aggregates read in `operator: tenant overview`. The export
  and the support view instead read through a session bound to the target tenant, so row-level security keeps
  every other tenant out of them.
- **Proven MFA** (TEMPA-173, [below](#operators-prove-mfa-tempa-173)): with `TEMPA_OPERATOR_MFA` on (the
  default on the production hosts) the sign-in must also prove multi-factor authentication.
- **Known to tempa-web**: `GET /v1/me` answers `"operator": true` for an operator (false for everyone else), so
  tempa-web shows the operator console (TEMPA-057). tempa-api checks every operator call itself.

### Operators prove MFA (TEMPA-173)

One phished operator password must not reach every tenant (threat model T-OPS-2), so Tempa checks the second
factor itself instead of relying only on the Devleaps directory's Conditional Access:

- An operator's Entra access token proves MFA when its `amr` contains `mfa`, or its `acrs` names one of
  `TEMPA_ENTRA_MFA_AUTH_CONTEXTS` (the login policy's rule, `services/login_policy.mfa_proven_entra`).
- Without that proof the person is no operator for the request: `GET /v1/me` answers `"operator": false` and
  `"operator_refused": "<why, and the fix>"`, every `/v1/operator/...` route and every MCP operator tool
  answers 403 with that message ("Operator actions need a sign-in with multi-factor authentication ... Sign out,
  then sign in again with your second factor."), and tempa-web's operator console shows the message with a
  **Sign out** button instead of disappearing. Everyone else keeps the plain 403; `operator_refused` is null.
- `TEMPA_OPERATOR_MFA`: unset means on for the production hosts (`TEMPA_PRODUCTION_HOSTS`) and off elsewhere;
  `true` or `false` overrides it. Whether a token carries `amr` depends on the directory: Entra puts `mfa` in
  `amr` when the sign-in used a second factor (a Conditional Access policy that requires MFA does that); a
  sign-in that satisfied MFA earlier in the browser session can carry it too. Check on dev with
  `TEMPA_OPERATOR_MFA=true` before relying on it ([operations.md](operations.md#operators-prove-mfa-tempa-173)).
- **Step-up for destructive actions** (optional): with `TEMPA_OPERATOR_STEP_UP_AUTH_CONTEXT=c<n>` (a Conditional
  Access authentication context id, `c1` to `c25`), deleting and exporting a tenant (`DELETE
  /v1/operator/tenants/{id}`, `POST …/export`, and the MCP tools on them) also need that context in the token's
  `acrs`. Without it: 403 with `WWW-Authenticate: Bearer error="insufficient_claims", claims="<base64>"` (the
  claims challenge Microsoft's libraries understand) and a message to sign in again at `/login?step_up=c<n>`;
  tempa-web's login then asks Entra for the context (`claims` and `prompt=login` on the authorize request), so
  the context's Conditional Access policy (for example "MFA every time") runs. 403 rather than 401: the
  sign-in is valid, and tempa-web reads 401 as signed out.

**Support view without impersonation** (TEMPA-057). To help a tenant, an operator reads its tree, the
effective profile of any of its nodes (optionally as one of its users sees it), a fleet summary (counts only,
no people) and its newest audit entries: `GET /v1/operator/tenants/{id}/support` and
`…/support/nodes/{node}/effective`. Each read opens a session **bound to that tenant** (as if it were the
tenant's own request: row-level security scopes every query to it, so nothing of another tenant can show up),
records `tenant.support_view` in the tenant's audit log (its platform owner and auditors see that Devleaps
looked, and what) and in the home tenant's, and then turns the session read-only (`SET TRANSACTION READ ONLY`).
There is no login-as-user: the operator never gets a token, a session or a role in the tenant, and nothing is
done in anyone's name. Binding to the tenant was chosen over a system context bound to the tenant id in each
query: a forgotten `WHERE` in a view cannot leak another tenant.

Operators use the console in tempa-web (`/operator`, [web.md](web.md)), the MCP tools
([mcp-server.md](mcp-server.md#operator-tools)) or the API with an Entra access token for tempa-api (the same
audience tempa-web uses). The runbook is in [operations.md](operations.md#operator-console-tempa-057).

## Partner tenants (TEMPA-168)

Devleaps' clients are tenants Devleaps manages as their **partner**: it creates them, gives its consultants
roles in them, and (TEMPA-169) hands them its standards. Code in `api/tempa_api/services/partners.py`, routes
in `routes/partner.py`, migration `0022`.

**Model.** `tenants.kind` is `standard` or `partner`; only operators set it
(`PATCH /v1/operator/tenants/{id}/partner {"kind": "partner"}`). A client names its partner in
`tenants.partner_id`. One level: a partner is never a client and a client never a partner (409), a partner
with clients stays one until they are detached, and the home tenant is nobody's client. A partner with clients
cannot be deleted (409: detach them first).

**Who manages clients.** `partner_admin`, a role on the partner tenant's node, granted like any other role (it
exists only in a partner tenant: elsewhere 422, and the People view does not offer it), and the partner's
platform owners: the `partner.manage` permission on the tenant node, in a tenant whose kind is `partner`.
Everyone else gets 403 on `/v1/partner/...`. A device token (`tempa login`) gets 403 on a client's export,
partner access, status, plan and billing: those happen in the browser or the MCP server (#578, see
[Device tokens are scoped down](#roles)).

| Endpoint | Does |
|----------|------|
| `GET /v1/partner/clients[?q=&status=&billed_to=&sort=&order=&limit=&offset=]` | one page of the partner's clients (TEMPA-253): status (and `suspended_by`), plan, who pays (`billed_to`), `owner` (whether it has a platform owner of its own: `joined`, `invited`, `expired` or `none`; never who), counts (users, nodes, devices active in 30 days, the partner's people in it), Entra directories and directory requests. `q` searches the id and name; `sort` is `name` (default), `id`, `created_at` or `status`; `limit` 1-200 (default 50). `total` counts every match on the server, `next_offset` is the next page (null on the last), `plans` and `default_plan` are what a new client can be put on |
| `POST /v1/partner/clients` `{"id", "name", "platform_owner"?, "entra_tenant_ids"?, "plan"?, "billed_to"?, "colleagues"?}` | create a client (`partner.client_create`, with the plan, payer and how many colleagues) on `plan` (default the catalogue's default; 400 for an unknown one) paid by `billed_to` (`client`, the default, or `partner`; choosing either is refused to a device login, #578); the platform owner gets an invite (link returned when no mail is sent); each directory becomes a **request** an operator approves (409 when another tenant has it, without saying which). `colleagues` (`[{"email", "role"}]`, at most 20; TEMPA-253): the partner's own people get that role (default `developer`, never `partner_admin`) on the client's tenant node, each a `partner.access_grant` as below, answered in `colleagues`. Each must be a person of the partner with an account (404 or 409 before anything is created); a device login cannot name colleagues |
| `GET /v1/partner/clients/{id}` | one client plus the roles the partner's people hold in it (`access`) and its `nodes` (key, name, kind, path in tree order: where a role can be given; structure only, TEMPA-253) |
| `POST /v1/partner/clients/{id}/suspend`, `…/reactivate` | suspend (`suspended_by = partner`) or reactivate a client; an operator's suspension is the operators' to lift (409). Delete stays operator-only |
| `POST /v1/partner/clients/{id}/export` | the client's export (the same file as the operator's), audited `partner.client_export` |
| `POST /v1/partner/clients/{id}/access` `{"email" or "user_id", "role", "node"?}` | give one of the partner's own people (a user of the partner tenant with an account) a role on a client node (default its tenant node): their user in the client is created for their account when missing, the role has source `partner` (`partner.access_grant`). Never `partner_admin` |
| `DELETE /v1/partner/clients/{id}/access/{user_id}/roles/{role}[?node=]` | take a partner role away (`partner.access_revoke`); roles the client gave are not the partner's (404) |
| `POST /v1/partner/clients/{id}/directories` `{"directory"}` | ask the operators for an Entra directory for the client |
| `GET /v1/partner/people` | the partner's people across its clients (TEMPA-291): per person (`person`, their account id) the roles the partner gave in each client, device logins not revoked, live MCP connections, `client_roles` (the client gave them a role itself; never which) and when they were last active |
| `POST /v1/partner/people/{person}/revoke` `{"confirm": true}` | revoke a leaver everywhere (TEMPA-291): every partner role of the person ends in every client; in a client where they hold no role any more, their devices and MCP connections (and sign-ins to per-user MCP servers) end too. A role the client gave stays, with their devices there. Idempotent (`changed: false`). Refused to a device login |

Any other id answers 404 *"no client …"*, whether the tenant exists or belongs to another partner.

**A leaver** (TEMPA-291). The *People across clients* tab on `/partner` lists each of the partner's people with
the roles the partner gave them per client. *Revoke everywhere* asks for confirmation, naming every client and
what ends there, then calls `POST /v1/partner/people/{person}/revoke`. Each client is its own transaction, so a
retry after a failure finishes the rest. Audited in each client (`partner.access_revoke` per role with
`details.everywhere`, `device.revoke` per device, `mcp.token_revoke` per connection, and one
`partner.person_revoke` with the counts) and in the partner tenant (`partner.access_revoke` per role and one
`partner.person_revoke` with the counts per client). The person's own login to the partner tenant is not
touched: remove them there as any member.

**Consultants in a client.** A person with a partner role in a client switches into it like into any of their
tenants ([One person in several tenants](#one-person-in-several-tenants): tempa-web's switcher,
`X-Tempa-Tenant`, `tempa login --tenant <client>`), under the client's login policy, and works there like a
member with exactly those roles. The client's People view labels the roles **Partner**; its admins revoke them
like a `manual` role (`?source=partner`, audited `partner.access_revoke` with `by: client` in both tenants), and
`GET /v1/tenant/partner` (member.read on the tenant node) names the partner and lists its people's roles. A
client leaves partner management altogether only through an operator: `PATCH …/partner {"partner_id": null}`
detaches it and ends every partner role in it (audited with `by: operator`).

**Isolation.** The `tenants` policy is unchanged: a partner's requests see the partner's own row only. A wider
policy (`partner_id = tempa.tenant_id`) was rejected: every query of a partner's request would then see its
clients' rows (platform settings, login policy and directories included), code expecting one tenant row would
see several, and the counts would need the same exception on users, nodes and devices, which is client data.
Instead the partner reaches its clients through reviewed system-context helpers that filter on
`partner_id = the caller's tenant` (`partner: the partner's own clients`, `partner: create a client tenant`,
`partner: change a client's status`, `partner: request a client's directory`; listed in `tests/test_rls.py`)
and return aggregates and management facts only, and through a session **bound to the client** for everything
inside it (partner roles, the export), where row-level security keeps every other tenant out and only
`members.source = partner` rows are read or changed. Client data reaches the partner only through the explicit,
audited export.

**Audit.** In the client and the partner tenant: `partner.client_create`, `partner.client_suspend`,
`partner.client_reactivate`, `partner.client_export`, `partner.access_grant`, `partner.access_revoke`,
`partner.person_revoke`, `partner.directory_request`; operator decisions `partner.directory_approve` / `partner.directory_deny` and
`tenant.partner_change` also in the home tenant.

**A suspended partner** manages nothing (its requests answer 403, TEMPA-055), but its clients keep working,
and so do the roles its people hold in them: they are the clients' roles, which the clients' admins or an
operator can revoke.

## Accounts, identities and memberships

Tempa owns who someone is, independent of any login provider (TEMPA-060, code in
`api/tempa_api/services/accounts.py`, tables from migration `0007`):

| Thing | What | Scope |
|-------|------|-------|
| **Account** (`accounts`) | a person: primary e-mail (the one it was created with) and name | global |
| **Identity** (`identities`) | one way the account signs in: `provider` + the provider's stable `subject`, the e-mail the provider gave at the last sign-in, whether the provider verified it, last login | global, unique per (provider, subject) |
| **User** (`users`) | the account's membership in one tenant: e-mail and name as that tenant knows them, default team, roles in `members` | per tenant (row-level security as every tenant table) |

Identities per provider:

| Provider | Subject | E-mail verified |
|----------|---------|-----------------|
| `entra` | `<directory id>/<object id>`: an oid is unique only inside its directory | only with `xms_edov` and a directory or domain Tempa trusts ([the rule](#verified-e-mail-for-entra-xms_edov), TEMPA-061); otherwise never: Entra user names and mail attributes are set by the directory's admins, not proven by the person |
| `demo` | the demo user's id (dev only, [demo.md](demo.md)) | never (`.invalid` addresses) |
| `devtools` | the e-mail given to `python -m tempa_api.devtools seed` (development and tests) | never |
| `google` | Google's `sub` (TEMPA-062) | Google's `email_verified`; the Workspace domain (`hd`) is kept on the login for joining by domain |
| `github` | the numeric GitHub user id (logins can be renamed) | only when the account's **primary** address is verified at GitHub (`GET /user/emails`); another verified address never stands in |
| `oidc` | the installation's OIDC provider's `sub` (TEMPA-336) | only the standard `email` claim with `email_verified` true; an address from another claim (`TEMPA_OIDC_EMAIL_CLAIM`) never ([Your own OIDC provider](#your-own-oidc-provider-tempa-336)) |
| `email` | the normalised (trimmed, lower-cased) address (TEMPA-063) | always: the person used a one-time link or code sent to it ([E-mail link and code](#e-mail-link-and-code-tempa-063)) |

**Sign-in** is provider-neutral: a provider verifies its own token and hands `sign_in(session, identity,
tenant_id)` a `ProviderIdentity` (`auth/identity.py`: provider, subject, e-mail, e-mail verified, name). The
caller has already decided which tenant the login enters (for Entra: [the directory
mapping](#tenants-which-tenant-a-request-works-in)). `sign_in` finds the identity, else creates it (on an
existing account when it links, see below, else on a new one); then finds the account's user in that tenant,
else creates it. Roles are not part of sign-in: the Entra path then syncs config-sourced roles from the
token's groups as before. The exceptions are invites and verified domains: when the identity's e-mail counts
as verified (the same rule as linking, below), `sign_in` accepts the tenant's pending invites for that address
([Invites](#invites)) and then applies the join policy of the tenant's verified domain for it ([Verified
domains](#verified-domains-and-joining-by-e-mail-domain)). A new provider only adds a `ProviderIdentity`;
nothing else changes.

**No account linking at sign-in; Add a login (TEMPA-212).** A sign-in never joins a new login to an existing
account. Before TEMPA-212 a *new* identity whose provider-verified e-mail matched the verified e-mail of exactly
one account joined it (`account.link`): a former employee with the work address verified on a personal GitHub
or Google account signed in to their old account and kept its roles. Now:

- A new identity whose provider-verified e-mail is the verified e-mail of any existing identity is refused
  before anything is created (`LinkRequired`, reason `link_required`): *"This e-mail address belongs to an
  existing Tempa account. Sign in with the login you used before, then add this one under Your logins (Add a
  login)."* tempa-web shows it on `/login`; the device page and MCP sign-in show it as a refusal. The e-mail
  sign-in sends no mail for such an address (its answer page stays the same for every address).
- **Add a login** (tempa-web *Your logins*, `/settings/logins`; API `routes/logins.py`): signed in in the
  browser (not with a device or config token, nor through the MCP server), `POST /v1/me/logins/start`
  `{"provider"}` gives a signed link request (10 minutes) for the account, user and tenant of this sign-in;
  the browser runs that provider's sign-in at `/v1/auth/<provider>/start?link=` (Microsoft:
  `/v1/auth/entra/start?link=`); its callback shows *"Add your <Provider> login <address> to the Tempa
  account of <address>?"*, and only a POST from that page (`/v1/auth/link/confirm`, same origin, the sign-in
  cookie and its one-time value) adds it (`account.login_added`, provider only). A cross-site start or
  confirmation is refused (403). The e-mail sign-in cannot be added (a new address is a new account).
- An account that holds roles from Entra groups (`source = config`) in some tenant is managed in an Entra
  directory: only a Microsoft login can be added to it (403 otherwise).
- A login that belongs to another account is never moved (409). `GET /v1/me/logins` lists the account's
  logins (provider, address, last use; no subjects) and the providers that can be added;
  `DELETE /v1/me/logins/{id}` removes one (`account.login_removed`), never the last one (409).
- **Entra group roles need an Entra sign-in.** Roles from Entra groups (`source = config`) are only replaced
  at an Entra sign-in, so a principal that did not sign in through Entra (Google, GitHub, an e-mail link, and
  a device or MCP connection one of those approved) does not carry them (`principal_for(config_roles=False)`).
  Roles granted in Tempa (`manual`, `partner`) apply to every login. The one exception is the installation's
  own OIDC provider with a groups claim, in the home tenant (TEMPA-336): its sign-ins replace those roles
  too, so it carries them there (`services.users.group_roles_apply`), and an account holding group roles can
  add an Entra or an OIDC login only.

**Existing linked logins keep working.** Identities linked before TEMPA-212 stay on their account and sign in
as before; they just no longer carry Entra-group roles unless they are the Entra login. A device that logged
in before TEMPA-067 has no recorded login and is treated as not Entra: run `tempa login` again to get the
group roles on it. Other cases, as before (fail closed):

- an unverified e-mail never blocks or links anything: such a login gets its own account;
- an existing identity always signs in to its own account. When its e-mail changes at the provider, the new
  address is stored but marked unverified, and later sign-ins never mark it verified again: someone who
  changes their own login's address to yours cannot take over your account.

**Users from before accounts.** Migration `0007` gives every existing user an account and, where it can, an
identity (operations: [Migration 0007](operations.md#accounts-and-identities-migration-0007)). Sign-in still
recognises a user by its old per-tenant subject (`users.subject`, the Entra oid): a user without an account
(created by the previous release during a rolling deploy) is adopted, and an account without an identity gets
one, exactly as the old lookup found them. A user whose old subject belongs to an account with another
identity of the same provider is never taken over: the sign-in is refused with 409. `users.subject` is still
written so the previous release keeps working; a later release drops it and makes `users.account_id`
required.

**Who can see accounts and identities.** Both tables are global (no tenant column) but forced under row-level
security like every other table:

| Table | Tenant context | System context |
|-------|----------------|----------------|
| `identities` | nothing: no rows, no writes | everything |
| `accounts` | read-only, the accounts of its own users (policy `tenant_members_read`: an `EXISTS` on `users`, which row-level security limits to the tenant) | everything |

Only `sign_in` writes them, in one reviewed system-context block. A tenant never sees identities, not even its
own users': they would show which other logins a person has (another employer's directory, a private Google
account). **Privacy:** an account's primary e-mail and name are visible to every tenant the person belongs
to, so a consultant's account created by their Devleaps login shows that address to the client tenant too.
The API does not expose accounts to tenants: the member list (TEMPA-064) shows the tenant's own `users.email`
and name, and `GET /v1/me/tenants` (TEMPA-066) shows a person only their own memberships. Accounts and
identities are personal data (see [operations.md](operations.md#data-protection-and-residency)).

## One person in several tenants

A consultant works for two clients: one account, a user in each tenant (TEMPA-066). The sign-in still maps to
one tenant (its directory's, [above](#tenants-which-tenant-a-request-works-in)); from there the person reaches
the others they belong to.

**Which tenants.** `GET /v1/me/tenants` lists every tenant the signed-in account has a user in: id, name, the
distinct roles the person holds there, and which one is `current` (this request's) and which is `signin` (the
login's own). It reads users and members across tenants, but only of the caller's account, in a reviewed
system context (`services/accounts.py: tenants_of`). A user from before accounts lists its own tenant only.

**Switching: `X-Tempa-Tenant`.** A request may name the tenant it works in with the `X-Tempa-Tenant` header.
tempa-api never trusts it: after verifying the login it looks up the same account's user in that tenant
(`member_in`, reviewed system context, one account only). No user there, an unknown tenant, or a malformed
value: **403** (*"You are not a member of tenant …"*) or 400, and nothing else happens (fail closed). With a
user there, the request's session is bound to that tenant (row-level security) and the principal is that
user. Their directory's Entra groups mean nothing in another tenant, so the config/Entra role sync does not
run there: their roles in it are the ones granted in Tempa or by an accepted invite. tempa-web sends the
header from its tenant switcher ([web.md](web.md#several-tenants)); MCP clients may send it on their
connection ([mcp-server.md](mcp-server.md)). `POST /v1/auth/login` with the header records the switch in the
audit log of the tenant entered (`auth.login`, `details.signed_in_to`).

**Suspended tenants (TEMPA-055).** A tenant that is suspended, or being deleted, cannot be switched into,
joined by invite, or chosen with `tempa login --tenant`: 403 (`access_denied` on the token endpoint) with the
suspension message, before anything is created there. `GET /v1/me/tenants` still lists it, with its `status`,
so tempa-web shows it greyed out in the switcher. Switching never makes anyone an operator: that flag belongs
to a sign-in to the home tenant from its own directory.

**Device tokens stay in their tenant.** A device token is for one tenant; with `X-Tempa-Tenant` naming another
it gets 403 (*"This device is logged in to tenant …, not …. Run 'tempa login --tenant …'."*). A laptop holds one
login per tenant instead: `tempa login --tenant <id>` asks for the tenant before the sign-in
([Choosing the tenant at sign-in](#choosing-the-tenant-at-sign-in-tempa-113)). The confirmation page names
that tenant, and the device is issued there only. The CLI names the tenant again when it collects the tokens
(`POST /v1/device/token` with `tenant`); that only repeats the confirmed tenant. A poll naming any other
tenant gets `access_denied` and spends the code, even when the person belongs to both (#579): the tenant is
the one the person saw and confirmed, not one the client picks afterwards. A CLI from before TEMPA-113, which
names the tenant only when it polls, is refused the same way unless the page confirmed that tenant.
`device.login` in its audit log carries `details.requested_tenant` when the code asked for a tenant. Token
responses name the device's `tenant`.

**Joining another tenant by invite.** The invite token selects the tenant (`invitation_tenant`, a reviewed
system-context lookup by the token's hash). `POST /v1/invitations/accept` signs the person in to the invite's
tenant (`sign_in(..., tenant_id=<the invite's>)`), which creates or links their user there on the same
account, and then accepts. So someone signed in through tenant A's directory joins tenant B with B's link.
Only a pending, unexpired invite can do that: a used, withdrawn or expired one answers 410 before any user is
created. A device token cannot join another tenant (403). The answer names the tenant (`tenant`), and
tempa-web continues there.

**Repos.** `GET /v1/repos/resolve?remote=<git remote>` says whether a repo is registered in the caller's tenant
(`registered`, `node`); the CLI asks each tenant it is logged in to, to pick the tenant a repo belongs to
([cli.md](cli.md#several-tenants)). A repo of a node the caller may neither see (`tree.read`) nor get the
profile of (TEMPA-215) is answered like an unregistered one, and the endpoint counts against the profile rate
limits.

## Choosing the tenant at sign-in (TEMPA-113)

A consultant who works in a client's tenant chooses it before signing in, instead of signing in to their own
tenant and switching afterwards.

**The order.** Every sign-in enters one tenant, the first that applies:

1. **the tenant asked for**: `tempa login --tenant <id>` (with the device code), tempa-web's
   `/login?tenant=<id>` (through the Entra or Google/GitHub round trip), an invite link, or `X-Tempa-Tenant`.
   Entered only when the person belongs to it, holds a pending invite there for a provider-verified address
   (which the sign-in then accepts), or may join it through its verified domain; else refused (*"You are not a
   member of tenant …"*). An Entra address that is not verified ([above](#verified-e-mail-for-entra-xms_edov))
   never joins by address: the person opens the invite link first;
2. **the directory's tenant**: an Entra sign-in from a directory assigned to a tenant (or the installation's
   own) enters that tenant, with its groups;
3. **the account's only tenant**: a sign-in from a directory no tenant claims (or Google, GitHub) whose
   account belongs to one tenant;
4. **the person chooses** among several: a choice page on the device page and in tempa-web
   (`/choose-tenant`); a request without a tenant (an API or MCP client) works in the first active one and
   switches with `X-Tempa-Tenant`;
5. **pending invites** for a provider-verified address, when the account belongs to no tenant yet (TEMPA-063);
6. **a verified domain** that lets people join ([Verified domains](#verified-domains-and-joining-by-e-mail-domain)).

Steps 1 and 3 to 6 are one function for every login (`services/signin_tenant.py: choose_tenant`); step 2 is
`tenancy.tenant_for_entra`. A tenant asked for that is suspended (or being deleted) is refused with the
suspension message before anything is created there (TEMPA-055). A login whose directory has no tenant has
no tenant of its own: `GET /v1/me` answers `signin_tenant: null` (and `/v1/me/tenants` `signin: null`), so
tempa-web keeps naming the chosen tenant on every request.

**The device flow.** `POST /v1/device/code` takes `tenant` (a tenant id, else `invalid_request`), keeps it on
the authorization (`device_authorizations.requested_tenant`, migration `0015`) and echoes it in the answer
(a CLI can tell a control plane that supports it). After the code is entered, the verification page says
*"Connecting <device> to <tenant id>"* before the sign-in: the id as the code gave it, never the tenant's name
(TEMPA-235: anyone can make a code for any id, so the page would be a name oracle), and an unknown id reads
the same way, so the page never confirms whether a tenant exists. A user code may be entered at most five times
on `/device` (`device_authorizations.entries`, migration 0051); after that it is refused for good and
`tempa login` makes a new one. After the sign-in:

| The person | The page | The CLI |
|------------|----------|---------|
| belongs to the tenant (or holds a verified-address invite, or may join by domain) | *"… is now signed in as … in <tenant>"* | tokens for that tenant |
| does not (or the tenant does not exist) | 403, *"You are not a member of tenant …. Run 'tempa login' without --tenant to use your own tenant."* | `access_denied` at once (the code is refused for good, `routes/device.py: deny_authorization`) |
| the tenant is suspended | 403 with the suspension message | keeps waiting: the code stays pending, as for any suspended tenant |

Without `--tenant` nothing changes. The same applies to a Google or GitHub sign-in on the device page.

**tempa-web.** `/login?tenant=<id>` carries the choice across the Entra round trip in a signed short-lived
cookie (`tempa_oidc_tenant`, HMAC like the session) and signs in with `X-Tempa-Tenant`; tempa-api enters the
tenant only by the order above, and a refusal is shown on `/login` (`not_a_member`, `suspended`). For Google
and GitHub the choice goes along with `/v1/auth/<provider>/start?tenant=` (TEMPA-062). The tenant switcher
(TEMPA-066) stays for later switches ([web.md](web.md#sign-in)).

## Microsoft for any organisation (TEMPA-061)

People of every company that uses Microsoft Entra can sign in to tempa-web and the device page with their own
work account, not only people of the installation's own directory. Off by default: `TEMPA_ENTRA_MULTI_TENANT`
on tempa-api and `TEMPA_WEB_ENTRA_MULTI_TENANT` on tempa-web (both `true`, after the app registration change
in [operations.md](operations.md#microsoft-sign-in-for-any-organisation-tempa-061)). Off, everything is
exactly as before: one directory, its keys, its issuer.

**Verification** (`api/tempa_api/auth/entra.py`, `EntraVerifier(multi_tenant=True)`):

- sign-in through the `organizations` authority (`login.microsoftonline.com/organizations/oauth2/v2.0/...`) on
  the device page and in tempa-web: every work or school directory, no personal accounts;
- signature against the common keys (`login.microsoftonline.com/common/discovery/v2.0/keys`), audience
  (`TEMPA_ENTRA_AUDIENCES`), expiry and `oid` as before;
- the **issuer per token**: the token's `tid` must be a directory id, and `iss` must be exactly that
  directory's issuer, `https://login.microsoftonline.com/<tid>/v2.0` or the v1 `https://sts.windows.net/<tid>/`.
  A token whose `iss` names another directory than its `tid` (or the `common` placeholder, or another host)
  is refused with 401, so a token cannot pass itself off as another directory's;
- **personal Microsoft accounts** (directory `9188040d-6c67-4c5b-b112-36a304b66dad`: outlook.com, live.com)
  are always refused (401). There is no setting to allow them.

**Which tenant.** The directory mapping is unchanged ([Tenants](#tenants-which-tenant-a-request-works-in)): a
directory an operator assigned to a tenant (or the installation's own) enters that tenant with its groups. A
directory **no tenant claims** is not a dead end and not a way in either: it enters a tenant the way a Google
or GitHub login does (`services/signin_tenant.py`), in this order:

1. an **invite** (`POST /v1/invitations/accept` with the invite's token, or a requested tenant with
   `X-Tempa-Tenant` the person belongs to);
2. the account's **memberships**: one, that one; several, a choice page on the device page and in tempa-web
   (TEMPA-113; an API client without `X-Tempa-Tenant` works in the first active one);
3. a **verified domain** that lets people join ([Verified domains](#verified-domains-and-joining-by-e-mail-domain)),
   only when the Entra e-mail counts as verified ([below](#verified-e-mail-for-entra-xms_edov)).

Otherwise 403 (*"Your Entra directory … is not connected to a Tempa tenant on this installation. You are not
part of a Tempa organisation yet. Ask your organisation's Tempa admin for an invite, then open the invite
link."*), and nothing is created: no tenant, user, account or identity. Directories are still assigned only by
the operators (`entra_tenant_ids`, [operations.md](operations.md#operator-console-tempa-057)); a sign-in never
assigns one. tempa-web shows the message on `/login`, or, when an invite link is waiting, keeps the sign-in and
continues at `/invite` so the person can accept it.

**Never across directories.** An unassigned directory's sign-in is a switched sign-in in the tenant it enters
(`auth.deps._switched_principal`): its `groups` claim maps no roles there (only roles granted in Tempa or by
the invite), and it is never an operator or a bootstrap admin. Groups map roles only in the tenant the
directory is assigned to, through that tenant's config; operators and the home tenant's bootstrap admins
still need the installation's own directory (`tenancy.is_operator`, `tenancy.bootstrap_applies`), and another
tenant's bootstrap admins one of its assigned directories. Tested in `api/tests/test_microsoft_any_organisation.py`.

### Verified e-mail for Entra (`xms_edov`)

An Entra e-mail counts as verified (account linking, accepting invites by address, joining by domain) only when
**both** hold (`tenancy.entra_email_trusted`, `signin_tenant.entra_email_verified`); otherwise it is unverified,
as before (fail closed):

1. **the token vouches for the address**: the optional claim `xms_edov` ("e-mail domain owner verified") is
   true, and the token's `email` claim is the address Tempa uses (`preferred_username`). Entra sets
   `xms_edov` when the address's domain is verified in the user's directory (only one directory can verify a
   domain, by DNS) or, for a guest, when Microsoft proved the address (one-time passcode, Microsoft or Google
   account). Without the optional claim on the app registration it is never true;
2. **Tempa trusts where it comes from**: the directory is assigned to a tenant by the operators, or a tenant
   verified the address's domain in Tempa (DNS, [Verified domains](#verified-domains-and-joining-by-e-mail-domain)).
   So a customer's directory that nobody assigned yet only gets verified e-mails at a domain its company
   proved to Tempa as well.

The answer is stored on the identity when it is first created and then holds for every tenant (as for Google
and GitHub, TEMPA-060): an identity created unverified, such as every Entra identity from before TEMPA-061,
stays unverified. Such people still sign in; they accept invites with the link.

### Admin consent for customer directories

A multi-tenant app needs consent in each customer directory before its people can sign in (Microsoft blocks
user consent for apps of unverified publishers, so plan on admin consent). A global admin (or privileged role
administrator) of the customer's directory opens, once:

```
https://login.microsoftonline.com/<customer directory id>/adminconsent?client_id=<tempa client id>&redirect_uri=https://tempa.devleaps.nl/api/auth/callback
```

This creates Tempa's service principal in their directory and consents to `openid`, `profile`, `email`,
`offline_access` and `access_as_user` for the organisation. Entra then returns to tempa-web's sign-in callback
(a registered redirect URI), which shows *"Your organisation consented to Tempa"* on `/login` (or the refusal).
The operator console shows this link per directory of a tenant, and builds it for a directory not assigned yet
(tenant detail, *Admin consent*, [web.md](web.md)); it changes nothing in Tempa. Consent alone gives nobody
access: the directory still enters a tenant only as above.

## Google and GitHub (TEMPA-062)

People sign in to tempa-web and the device page with Google (OpenID Connect) or GitHub (an OAuth app) as well
as with Microsoft. Code: `api/tempa_api/auth/providers.py` (the providers), `auth/user_tokens.py` (Tempa's
tokens), `routes/signin.py` (the flow), `services/signin_tenant.py` (the tenant), and in tempa-web
`/api/auth/provider` ([web.md](web.md#google-and-github-tempa-062)).

**Tempa is the session authority for these logins.** tempa-web calls tempa-api with Entra access tokens, which
Entra issues for tempa-api. A Google or GitHub token is not for tempa-api, so tempa-api completes the provider
login itself and issues its own short-lived credentials, signed like device tokens (HS256 with
`TEMPA_TOKEN_SECRET`, issuer = `TEMPA_PUBLIC_URL`) and kept apart by `typ` and audience. Entra tokens work
exactly as before; nothing about them changed.

| Token | `typ` | Audience | Lifetime | Holds |
|-------|-------|----------|----------|-------|
| **User access token** | `user` | `tempa` | `TEMPA_USER_TOKEN_TTL_SECONDS` (1 hour), never past the sign-in's end | `sub` (the user), `tid` (tenant), `acc` (account), `idp` (`google`, `github` or `email`), `ids` (the identity's subject), `email`, `sxp` (end of the sign-in), `sat` (its start) and `mfa` (the provider proved MFA, [Login policy](#login-policy-tempa-067)) |
| **Refresh token** | `user_refresh` | `tempa-refresh` | until the sign-in ends: the tenant's login policy `session_hours`, else `TEMPA_USER_SESSION_HOURS` (12), after it began | the same claims; renews the access token at `POST /v1/auth/token` |
| **Login code** | `login_code` | `tempa-web` | 60 seconds, works once | handed to tempa-web in the redirect; only redeemable with tempa-web's PKCE verifier |
| **Sign-in state** | `signin_state` | `tempa-signin` | 10 minutes | the pending sign-in in an httpOnly, `SameSite=Lax` cookie on `/v1/auth/` (state, nonce, PKCE verifier, the flow; after the provider, the verified login and the tenants offered) |

`get_principal` accepts a user access token beside device and Entra tokens: like a device token its tenant
(`tid`) is the request's (row-level security is bound to it), the user is looked up inside it and must still
belong to the account (`acc`), and a suspended tenant gets 403. `X-Tempa-Tenant` and joining another tenant by
invite work as for an Entra login (the same account's user there). A user token never makes anyone an
operator or a bootstrap admin ([Tenants](#tenants-which-tenant-a-request-works-in)), and there is no group or
role sync: roles come from Tempa only (invites, grants, domain joins). A token kind is never accepted as another: a refresh token, login code or
device token used as a user token gets 401.

**The flow.**

1. tempa-web (with its own `state` and S256 `code_challenge`, and `tenant` or `invite` when there is one) or
   the device page (`device=<user code>`) sends the browser to `GET /v1/auth/<provider>/start`. tempa-api puts
   a new state, nonce and PKCE verifier into the sign-in state cookie and redirects to the provider.
2. The provider returns to `GET /v1/auth/<provider>/callback` (the one redirect URI registered with it, for
   both flows). The `state` must equal the cookie's (constant-time; a mismatch shows an error page and leaves
   the cookie, so a forged callback cannot end a real sign-in), the code is exchanged with the PKCE verifier
   and the client secret, and the provider's answer becomes a `ProviderIdentity`:
   - **Google**: the ID token's signature (Google's keys), issuer, audience (our client id), expiry and nonce
     are checked; `email_verified` is honoured as Google sends it; `hd` (the Google Workspace domain managing
     the account, none for a personal account) is kept for joining by domain.
   - **GitHub**: `GET /user` (the numeric id is the subject) and `GET /user/emails`: the **primary** address,
     verified only when GitHub verified that address. No primary address: the sign-in fails.
3. The tenant is chosen (below), then `sign_in(session, identity, tenant)` creates or links the identity,
   account and user (linking only by provider-verified e-mail, [above](#accounts-identities-and-memberships)),
   accepts invites for a verified address and applies the tenant's verified-domain policy.
4. tempa-web gets a login code at `<TEMPA_WEB_URL>/api/auth/provider/callback` and redeems it server-side at
   `POST /v1/auth/token` (`grant_type=authorization_code`, `code`, `code_verifier`) for the access and refresh
   tokens, the tenant, the user and the invites the sign-in accepted. The device page approves the device
   authorization as an Entra sign-in does; the CLI's next poll gets its device tokens.

**Sessions you can end (TEMPA-229).** These tokens used to be stateless: signing out only dropped tempa-web's
cookies, and a copied refresh token worked for the rest of the sign-in. Now (`services/user_sessions.py`,
migration `0049`):

- Redeeming a login code starts a **session** (`user_sessions`, global, system only); its id is the `sid`
  claim of the access and refresh tokens. Every request with an access token checks the session.
- **Signing out**: tempa-web's `POST /api/auth/logout` (same-origin posts only, 403 otherwise) calls
  `POST /v1/auth/logout` with the session's token, which revokes it: its access tokens get 401 at once and its
  refresh token renews nothing. A Microsoft sign-in has no Tempa session; tempa-web drops its cookies either
  way.
- **Rotation**: every refresh token carries a `jti` and the session keeps the current one; a refresh gives a
  new refresh token and the old one stops working. Presenting an old one again (a copy is in use) revokes the
  whole session, except just after the rotation ([Refresh grace window](#refresh-grace-window)).
- **Login codes work once on every replica**: a redeemed code's `jti` goes into `spent_login_codes` (it used
  to be remembered in one process's memory).
- A refresh token from before TEMPA-229 (no `sid`) gets a session at its next refresh. Sessions and spent
  codes are deleted a day after they ended.

**Which tenant.** A Google or GitHub login has no directory, so the tenant comes from, in this order
(`services/signin_tenant.py`):

1. **a requested tenant**: the tenant of the invite whose link the person followed (`invite`, looked up by the
   token's hash; a spent or unknown token is ignored here and the invite page says why), or `?tenant=` on the
   login page, entered only when the person belongs to it or may join it through its verified domain (else
   *"You are not a member of tenant …"*);
2. **the account's memberships** (`tenants_of`): one tenant, that one; several, tempa-api shows a "Choose an
   organisation" page (suspended tenants greyed out) and `POST /v1/auth/choose` continues with the one picked,
   only from the tenants offered and only in the browser holding the sign-in cookie;
3. **pending invites for the login's provider-verified address** (TEMPA-063, `invited_tenants`): one tenant,
   that one; several, the same choice page. The sign-in then accepts the invites, as it always does for a
   verified address, so the person need not have opened the invite link;
4. **a verified domain that lets people join** (TEMPA-065): the one tenant that verified the domain of the
   login's provider-verified address with policy `join` or `approval` and a default node, and, for Google, only
   when `hd` is that domain (`tenant_for_domain`). The sign-in then joins it (developer, or a join request).

Nothing else: no tenant is ever created, except by a person who came to sign up while self-serve signup is
open ([Self-serve signup](#self-serve-signup-tempa-105)). A login that matches none of these gets *"You are not part of a Tempa
organisation yet. Ask your organisation's Tempa admin for an invite, then open the invite link."* (tempa-web's
login page, or the device page; the device code stays pending), and nothing is stored about it. A suspended
tenant (or one being deleted) is refused with its message before anything is created there (TEMPA-055).

**Configuration and the off switch.** A provider is on only when both its client id and secret are set
(`TEMPA_GOOGLE_CLIENT_ID`/`TEMPA_GOOGLE_CLIENT_SECRET`, `TEMPA_GITHUB_CLIENT_ID`/`TEMPA_GITHUB_CLIENT_SECRET`,
the secrets from the vault, [operations.md](operations.md#google-and-github-sign-in-tempa-062)). Half a
configuration, or a provider without `TEMPA_TOKEN_SECRET`, refuses to start. A provider that is off is not
listed by `GET /v1/auth/providers` (so the login pages do not show it) and its routes answer 404;
`POST /v1/auth/token` answers 404 when neither is on. Which providers a tenant allows is its [login policy](#login-policy-tempa-067).

**Security notes.**

- State, nonce (Google) and PKCE (S256) on every provider sign-in, and PKCE again between tempa-web and
  tempa-api for the login code. Redirect URIs are exact: `<TEMPA_PUBLIC_URL>/v1/auth/<provider>/callback` at
  the provider, `<TEMPA_WEB_URL>/api/auth/provider/callback` for tempa-web; neither is taken from the request.
- Login codes work once per replica (a replay on another replica still needs tempa-web's verifier). Refresh
  tokens are not stored: they stop when the sign-in ends, when the user is gone from the tenant or no longer on
  the account, or while the tenant is suspended, but a single sign-in cannot be revoked before that (a
  user token, like an Entra access token, lives at most an hour).
- Provider tokens are used once inside the exchange and never stored or logged; logs name the provider, the
  user id and the tenant only. The browser's sign-in routes (start, callback, choice) count against the
  per-address `signin` limit (TEMPA-056, [operations.md](operations.md#rate-limits-tempa-056)). The provider
  list and the token endpoint do not: tempa-web's server calls them for all its users from one address, and a
  login code or refresh token cannot be guessed.
- Google says an `email_verified` address is one Google verified, but for an address outside Gmail and
  outside a Workspace (`hd`) Google is not the mail provider, and the person may have lost the mailbox since.
  Such an address still links accounts and accepts invites (an invite goes to the address anyway), but never
  joins a tenant by domain.

| Endpoint | Does |
|----------|------|
| `GET /v1/auth/providers` | the configured providers: `{"providers": [{"id": "google", "name": "Google"}, …]}` |
| `GET /v1/auth/{provider}/start` | start a sign-in: `state` and `code_challenge` (tempa-web, with optional `tenant`, `invite`) or `device` (the device page) |
| `GET /v1/auth/{provider}/callback` | the provider's redirect |
| `POST /v1/auth/choose` | the tenant picked on the choice page (form field `tenant`) |
| `POST /v1/auth/token` | `grant_type=authorization_code` (`code`, `code_verifier`) or `refresh_token` (`refresh_token`): tokens, `tenant`, `user`, `accepted`; errors as OAuth (`invalid_grant` 400/401, `access_denied` 403 for a suspended tenant) |

## Your own OIDC provider (TEMPA-336)

An installation without Entra signs people in with its own OpenID Connect provider: Keycloak, Authentik, Okta,
Zitadel and the like. It is a login like Google (`oidc` in the table above): the same routes
(`/v1/auth/oidc/start`, `/v1/auth/oidc/callback`), the same sign-in cookie, tenant choice, `sign_in`,
Tempa-issued tokens and device approval, the same *Add a login* and the same rule against linking at sign-in.
Code: `api/tempa_api/auth/generic_oidc.py`; settings `TEMPA_OIDC_*` ([operations.md](operations.md#your-own-oidc-provider-tempa-336)).

- **Discovery.** `<TEMPA_OIDC_ISSUER>/.well-known/openid-configuration` names the endpoints and the key set.
  Its `issuer` must be the configured one exactly, and every endpoint https (http only on `localhost`, for a
  local Keycloak). tempa-api keeps the document for an hour and the keys until a token names one it does not
  hold, then fetches them again (a key rotation at the provider needs nothing from Tempa).
- **The sign-in.** Authorization code flow with PKCE (S256), a state and a nonce; the client secret goes to
  the token endpoint as HTTP Basic (the default of OpenID Connect), or in the form when the provider's
  discovery offers only `client_secret_post`.
- **The ID token** is checked for its signature (asymmetric algorithms only: `RS*`, `PS*`, `ES*`, `EdDSA`; a
  token signed `HS256` or `none` is refused, so a published key can never serve as an HMAC secret), issuer,
  audience (our client id; with several audiences `azp` must be ours), expiry (60 seconds leeway) and the
  nonce of this sign-in.
- **Claims.** The subject is `sub`. The e-mail comes from `TEMPA_OIDC_EMAIL_CLAIM` (default `email`): it
  counts as verified only when it is the standard `email` claim and `email_verified` is true, so a
  `preferred_username` or `upn` address never links, accepts an invite or joins by domain. The name comes from
  `TEMPA_OIDC_NAME_CLAIM`, the groups from `TEMPA_OIDC_GROUPS_CLAIM` (a list of strings, or one string; at
  most 500). A claim the ID token lacks is read from the userinfo endpoint, only when that answer is about the
  same `sub`; the ID token's own claims win.
- **MFA** ([Login policy](#login-policy-tempa-067)): proven when the ID token's `amr` contains `mfa`.

**Groups and roles.** With `TEMPA_OIDC_GROUPS_CLAIM` set, the provider is the **home tenant's directory**, as
an Entra directory is its tenant's. The config's `groups` bindings (`groups: [{id: developers, role:
developer, default: true}]` on a node; the id is the group as the provider sends it, for Keycloak the group
name, or its path with *Full group path* on) then apply to it:

- A person whose groups get a role from the home tenant's live config enters it like a member (the tenant
  choice counts it as a membership, `signin_tenant.oidc_directory`). Groups that give nothing there let
  nobody in: an account at the provider alone is not access, so self-registration at the provider is
  harmless. Invites, memberships and verified domains work as for every login.
- Every OIDC sign-in into the home tenant replaces the person's group roles (`source = config`) with what
  the groups give now (`services.users.sync_group_roles`, the same code as Entra's), audited as
  `role.change` by `oidc-sync`. Roles granted in Tempa are never touched. Leaving a group takes its role at
  the next sign-in; a device keeps what its login synced until it logs in again, as an Entra device does.
- Only in the home tenant: on a shared installation another tenant's group bindings never read the
  installation's provider (its group names would mean nothing there), and an OIDC login carries no group
  roles in another tenant.
- Without a groups claim the provider is no directory: roles come from Tempa only, as for Google and GitHub.

The installation's operators and bootstrap admins stay Entra-only; a self-hosted installation without Entra
gets its first platform owner from a group bound to `platform_owner` on the tenant node.

**Checked manually against Keycloak.** CI runs the provider against a real Keycloak (`api/tests/integration/
test_keycloak_oidc.py`, the `keycloak` job): a realm with a confidential client, a group mapper and a user;
the test signs in through Keycloak's login form and checks the identity, the groups and the refusals. To run it
locally:

```bash
docker run -d --name tempa-keycloak -p 8080:8080 \
  -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin \
  -v "$PWD/api/tests/fixtures/keycloak:/opt/keycloak/data/import:ro" \
  quay.io/keycloak/keycloak:26.0.7 start-dev --import-realm
cd api && TEMPA_TEST_KEYCLOAK_URL=http://localhost:8080 uv run pytest -m keycloak tests/integration
```

For a whole sign-in in the browser: run tempa-api with `TEMPA_OIDC_ISSUER=http://localhost:8080/realms/tempa`,
`TEMPA_OIDC_CLIENT_ID=tempa`, `TEMPA_OIDC_CLIENT_SECRET=tempa-keycloak-test-secret`,
`TEMPA_OIDC_GROUPS_CLAIM=groups` and `TEMPA_PUBLIC_URL=http://127.0.0.1:8000`, open the login page and sign in as
`ann` / `ann-password-1` (in the `developers` group).

## E-mail link and code (TEMPA-063)

People whose company has neither Entra, Google nor GitHub for Tempa sign in with their e-mail address: Tempa
mails a one-time link and a 6-digit code, and owning the mailbox is the proof. A fourth login in the Google
and GitHub framework above: the same sign-in cookie, tenant choice, `sign_in`, Tempa-issued tokens and device
approval. Code: `api/tempa_api/auth/email_login.py` (requests, links, codes), `routes/email_signin.py` (the
flow), `mail.py` (SMTP or Microsoft Graph), and tempa-web's login page ([web.md](web.md#e-mail-tempa-063)).

**The flow.**

1. The person enters an address: on tempa-web's login page (the form goes through `/api/auth/provider`, which
   adds tempa-web's state and PKCE challenge and continues with a 307, so the browser posts the address to
   `POST /v1/auth/email/start` and it never lands in a URL), or on the device page after the code
   (`?device=<user code>`). `GET /v1/auth/email/start` shows the same address form.
2. tempa-api answers with the same page whatever the address: *"If <address> can sign in to Tempa, a link and
   a code are on their way"*, with a field for the code. It stores a request (below) and puts its id, with
   the pending sign-in, in the signed sign-in cookie (20 minutes). A mail goes out only when the address can
   reach a tenant: `choose_tenant` for `ProviderIdentity(provider="email", subject=<address>,
   email_verified=True)` finds a membership (also through another login's account that the address links to),
   a pending invite for the address, the invite whose link the person followed, or a verified domain with
   joining on, and the same requested tenant (`?tenant=`) rules apply. Otherwise nothing is sent and the log
   counts it (`no tenant reachable, no mail`), without the address. The mail is sent in the background after
   the answer, so the answer takes as long either way.
3. The mail (subject *"Your Tempa sign-in link"*, the code is not in the subject so it does not show on a lock
   screen) holds `<TEMPA_PUBLIC_URL>/v1/auth/email/callback?token=<token>` and the code, valid **15 minutes**,
   once. It says what it is for (signing in, or connecting a device), and to ignore it and never share the
   code if the person did not ask.
4. The person clicks the link (`GET /v1/auth/email/callback`) or types the code into the page from step 2
   (`POST /v1/auth/email/code`). Either signs in once as that identity: the tenant is chosen (one tenant, or
   the choice page), `sign_in` creates or links the account (the address is provider-verified, so it links to
   an account whose other logins verified the same address, and accepts its invites), and the sign-in
   finishes as for Google: a login code for tempa-web, or the device approval.

**Requests are database rows, not stateless tokens** (`email_logins`, migration 0013). A link or code must work
once, also with several tempa-api replicas, so something shared must remember it was used; with that record,
the link needs no signed content and is 32 random bytes. The row holds the token's SHA-256, the code as an HMAC
with `TEMPA_TOKEN_SECRET` (the table alone cannot be brute-forced), an HMAC of the address, the address itself
only when a mail was sent, the wrong tries, the expiry and when it was used. Redeeming locks the row
(`SELECT … FOR UPDATE`) and sets `used_at` in the same transaction, so a second replica waits and then finds it
used. Rows are deleted a day after they expire. A global table, system context only (like `identities`).

**Bound to the browser that asked.** The link signs in only in the browser whose sign-in cookie holds that
request's id (the latest one asked for there). Opened anywhere else (a phone, a mail scanner that follows
links) it says to use the code in the first browser, and stays valid. So a link can never sign in a browser
that did not ask: someone who types another person's address on their own device page cannot use the link that
person clicks, and a link in an access log is useless on its own. The code only works on the page of the
browser that asked; anyone who reads it to a caller hands over the sign-in, which the mail warns against. So
that no other site can make the person's browser be "the browser that asked" (and the person's click then sign
in there, or approve that site's device), `POST /v1/auth/email/start` and `/code` refuse a request the browser
marks `Sec-Fetch-Site: cross-site` (403); tempa-web's 307 and the device page are same-origin in the clusters
and same-site locally (use the same host name, `127.0.0.1`, for both apps).

**No enumeration.** Every well-formed request gets the same page, the same cookie and a stored request (for an
unknown address without the address in clear and with a code nobody received), so wrong codes, the lockout and
the rate limits behave the same for an address that can sign in and one that cannot. Only an address that is
not an address at all gets the form back.

**Limits** ([operations.md](operations.md#rate-limits-tempa-056)):

- per client address: 10 requests and 30 codes or links a minute; per e-mail address (whoever asks): 3
  requests and 10 codes a minute (429 with `Retry-After`);
- **5 wrong codes lock a request** (code and link: ask for a new one), and an address takes at most **20 wrong
  codes a day** across its requests and all replicas (counted in the database); after that its codes are
  refused for the day, while its links still work. Guessing a 6-digit code therefore stays below 20 in a
  million per address per day.

**Configuration and the off switch.** Offered (listed by `GET /v1/auth/providers` as `email`, its routes
alive) only when mail really goes out: `TEMPA_MAIL_TRANSPORT=smtp` or `graph` (and `TEMPA_EMAIL_LOGIN`,
default true). In development `TEMPA_MAIL_TRANSPORT=console` with `TEMPA_EMAIL_LOGIN_DEV=true` offers it too,
the link and code then in the API log; tempa-api refuses to start with `TEMPA_EMAIL_LOGIN_DEV` on a production
host, like the demo mode. Otherwise its routes answer 404. Setup: [Microsoft
Graph](operations.md#outgoing-mail-microsoft-graph-tempa-196) (Devleaps) or
[SMTP](operations.md#outgoing-mail-smtp-tempa-063).

| Endpoint | Does |
|----------|------|
| `GET /v1/auth/email/start` | the address form, for tempa-web's start (`state`, `code_challenge`, optional `tenant`, `invite`) or the device page's (`device`) |
| `POST /v1/auth/email/start` | form `email`, the same query: store a request, mail the link and code when the address can reach a tenant, the same answer either way |
| `POST /v1/auth/email/code` | form `code`: the code, in the browser that asked |
| `GET /v1/auth/email/callback` | `token`: the link, in the browser that asked |

## Self-serve signup (TEMPA-105)

A person who heard about Tempa creates an organisation of their own: they sign in, name the organisation and
pick its tenant id, and land in tempa-web as its platform owner. **Off until `TEMPA_SIGNUP_ENABLED=true`**
(default `false`): then `GET /v1/signup/check` and `POST /v1/auth/signup` answer 404, a sign-in that asked for
signup is an ordinary sign-in ("not part of a Tempa organisation yet", nothing created), and tempa-web's
`/signup` says signup is not open yet with a contact link. Opening it is a product decision. Code:
`services/signup.py` (the rules), `routes/signup.py` (the form and endpoints), migration `0036`.

**The flow.**

1. tempa-web's public `/signup` lists the logins that can sign up (`GET /v1/signup`): Google, GitHub and
   e-mail when configured, and Microsoft when Microsoft for any organisation is on. Each starts a sign-in
   through tempa-api with `signup=1` (`/v1/auth/<provider>/start`, `POST /v1/auth/email/start`, and for
   Microsoft `/v1/auth/entra/start`, which otherwise serves MCP connections only). An e-mail signup gets its
   link and code even though the address reaches no tenant yet: the mail is the proof of the address.
2. After the login, instead of the tenant choice, tempa-api shows its own form *"Create your organisation"*
   (the verified login in the signed sign-in cookie, as for the choice page). It posts `name` and `tenant` to
   `POST /v1/auth/signup`. An invalid, reserved or taken id, or no name, shows the form again with what is
   wrong (400, 409); `GET /v1/signup/check?tenant=` answers the same question as JSON.
3. `signup.create` makes the tenant (active, on the catalogue's default plan: `tenants.plan` NULL), signs the
   person in to it (`sign_in`: account, identity, user) and grants them `platform_owner` on the tenant node
   (a manual role). Then the installation's default starter packs (`TEMPA_DEFAULT_TENANT_PACKS`, TEMPA-120)
   are published as its first config, as for a tenant an operator creates; a pack that fails is logged and
   left out, the organisation stays. The sign-in finishes in the new tenant like any other (a login code for
   tempa-web).

A login whose account already created all the organisations it may (below) just signs in: it lands in its
organisation instead of seeing the form.

**Abuse controls.**

| Control | Rule |
|---------|------|
| Rate limits | per client address, keyed by a SHA-256 of the address and kept in memory only: `signup` (the form, 3 a minute) and `signup_check` (60 a minute); the login itself counts against `signin` ([operations.md](operations.md#rate-limits-tempa-056)). Since TEMPA-105 every per-address bucket is keyed by the hash, so the limiter holds no client address at all |
| One organisation per account | `TEMPA_SIGNUP_TENANTS_PER_ACCOUNT` (1); an operator raises it for one account with `PUT /v1/operator/signup/allowance {"email", "tenants"}` (the account's primary address; `null` is the default again; 404 when no account has it), audited `signup.allowance_change` in the home tenant |
| Daily cap | at most `TEMPA_SIGNUP_DAILY_LIMIT` (50) organisations per 24 hours on the installation (0: no cap); over it the form says to try again tomorrow (503) |
| Reserved ids | the operators' reserved ids, the product's page names (`signup`, `pricing`, `status`, `login`, ...), the home tenant's id, any id containing `tempa` or `devleaps`, and `TEMPA_SIGNUP_BLOCKED_IDS` |
| A verified e-mail | the login's provider verified the address ([the providers' rules](#accounts-identities-and-memberships)); for Microsoft, the token's `xms_edov` (the directory verified the address's domain) counts too, for signup only: it does not make the identity's e-mail verified for linking (`signup_unverified`) |
| Blocked domains | `TEMPA_SIGNUP_BLOCKED_DOMAINS`, for example disposable mail services (`signup_blocked`) |
| The company already uses Tempa | an address at a domain a tenant verified ([Verified domains](#verified-domains-and-joining-by-e-mail-domain)) gets *"… already uses Tempa. Ask your organisation's Tempa admin for an invite"* (`signup_domain_taken`); a Microsoft directory a tenant claims gets `signup_directory_taken`. When the person already belongs to a tenant, they simply sign in there |

The checks, the allowance, the cap and the insert run under one advisory lock, so concurrent signups cannot
both pass a check. Refusals are logged with their reason only, never the address.

**Audit.** `tenant.create` in the new tenant (`actor` the person, `details.by_signup`, `details.plan`) and in
the home tenant (`actor` `signup`, the tenant id, name, plan and provider: no person), and `member.grant` of
`platform_owner` with `details.by_signup` in the new tenant. The `signups` table (global, `system_only`) keeps
which account created which tenant, for the allowance and the cap; it goes with the tenant or the account and
is never exported.

| Setting | Default | What |
|---------|---------|------|
| `TEMPA_SIGNUP_ENABLED` | `false` | open self-serve signup (needs `TEMPA_TOKEN_SECRET`) |
| `TEMPA_SIGNUP_TENANTS_PER_ACCOUNT` | `1` | organisations one account may create |
| `TEMPA_SIGNUP_DAILY_LIMIT` | `50` | organisations per 24 hours on the installation; 0 is no cap |
| `TEMPA_SIGNUP_BLOCKED_IDS` | `[]` | JSON list of tenant ids to refuse besides the reserved ones |
| `TEMPA_SIGNUP_BLOCKED_DOMAINS` | `[]` | JSON list of e-mail domains that cannot sign up |
| `TEMPA_LIMIT_SIGNUP_IP_PER_MINUTE`, `TEMPA_LIMIT_SIGNUP_CHECK_IP_PER_MINUTE` | `3`, `60` | the rate limits above |

## Login policy (TEMPA-067)

A tenant decides which logins may enter it, how long a sign-in lasts and whether the login provider must have
proven multi-factor authentication. The policy is the platform setting `login_policy`
([config.md](config.md#tenant-settings)); its platform owner changes it with `PATCH /v1/tenant/settings`, the
`update_tenant_settings` MCP tool or the *Login policy* card on tempa-web's Config page. Code:
`api/tempa_api/services/login_policy.py` (the rules, pure), applied where listed below.

| Key | Value | Unset (no policy stored) |
|-----|-------|--------------------------|
| `allowed_providers` | a non-empty subset of `entra`, `google`, `github`, `oidc`, `email`; `null`: every login | every login the installation offers |
| `session_hours` | 1 to 24: how long a web sign-in lasts (Tempa's user and refresh tokens, tempa-web's session cookie) | `TEMPA_USER_SESSION_HOURS` (12) |
| `device_days` | 1 to 90: a CLI device logs in again (`tempa login`) this long after its login; `null`: its refresh token's own lifetime (`TEMPA_REFRESH_TOKEN_TTL_DAYS`, 90, renewed on every use) | as `null` |
| `require_mfa` | only sign-ins whose login provider proved MFA (below) | `false` |

A policy is sent whole; a key left out takes its default. `{"login_policy": null}` removes it.

**Which providers can prove MFA.** Tempa never asks for a second factor itself: the login provider must say it
did, in the token Tempa receives.

| Provider | Proves MFA when | Notes |
|----------|-----------------|-------|
| `entra` (Microsoft) | the token's `amr` contains `mfa`, or its `acrs` names an authentication context listed in `TEMPA_ENTRA_MFA_AUTH_CONTEXTS` | Have Conditional Access require MFA for Tempa. tempa-web's requests carry the Entra access token for tempa-api: check that its tokens carry `amr` (v1 access tokens and ID tokens do); otherwise use an authentication context whose Conditional Access policy requires MFA and list its id. The device page uses the ID token |
| `google` | the ID token's `amr` contains `mfa` | Google sends `amr` only for some sign-ins (typically Workspace accounts with 2-step verification enforced); without it the sign-in is refused when MFA is required |
| `oidc` (TEMPA-336) | the ID token's `amr` contains `mfa` | the installation's own OIDC provider must send `amr` (Keycloak: an *Authentication Method Reference (AMR)* mapper and a flow that asks for a second factor; Okta sends it) |
| `github` | never | GitHub's OAuth tokens say nothing about how the person signed in, even with 2FA on: refused when MFA is required |
| `email` | never | the link or code proves one thing, the mailbox: refused when MFA is required |

**Where it applies.** Every way into the tenant checks the policy as it is at that moment, before anything is
created there (no user, accepted invite or domain join), and refuses with the reason (*"This Tempa
organisation does not allow signing in with GitHub. Sign in with Microsoft or Google."*, *"… requires
multi-factor authentication. A sign-in with an e-mail link cannot prove it …"*):

| Entry | Checked | Refused with |
|-------|---------|--------------|
| tempa-web with Microsoft | every request (`get_principal`): Entra renews its own tokens, so there is no Tempa refresh to wait for | 403; tempa-web's login page shows the reason |
| tempa-web with Google, GitHub or e-mail | the sign-in (`/v1/auth/<provider>/callback`, the e-mail link and code, the choice page), every request with the user token, and every refresh at `POST /v1/auth/token` | `error=provider_not_allowed` or `mfa_required` back to tempa-web; 403 on a request; `invalid_grant` (401) on a refresh, which ends the session |
| switching tenants (`X-Tempa-Tenant`) and accepting an invite (`POST /v1/invitations/accept`) | the tenant switched into or joined | 403 |
| invites and domain joins at sign-in | the tenant the invite or domain leads to (they happen inside `sign_in`, after the check) | as the sign-in |
| the device page (`/device`, every login) | the tenant the device is for; the code stays pending, so the person can sign in with a login that is allowed | the page says why |
| the CLI's token request (`POST /v1/device/token`, also with `tempa login --tenant`) | the tenant the device is for, with the login that approved it | `access_denied`, the code is spent |
| the CLI's refresh (`grant_type=refresh_token`) | the device's login (`devices.login_provider`, `login_mfa`, migration 0018) and `device_days` | `invalid_grant` (401): *"… Run 'tempa login' again."* |
| an MCP connection's sign-in ([MCP OAuth](#mcp-oauth-tempa-092), TEMPA-092) | the tenant chosen, with every login (Microsoft at `/v1/auth/entra/callback`), before the consent page, and again when *Allow* is pressed | the reason, with the way back to the client (`error=access_denied`) |
| an MCP connection (`/mcp`, `POST /v1/oauth/token`) | every request and every token, with the connection's login (`mcp_grants.provider`, `login_mfa`); with a policy stored, `session_hours` since the consent | 403 on `/mcp` for the policy, 401 once the session is over; `invalid_grant` on the token endpoint |

So after a policy change, **existing sign-ins of a login it no longer allows stop**: a Microsoft session in
tempa-web at its next request, a Google, GitHub or e-mail session at its next request or refresh (an access
token lives at most an hour), and a CLI device at its next refresh (within the hour of its access token). A
shorter `session_hours` ends running web sign-ins at their next refresh once they are that old (the user tokens
carry when the sign-in began, `sat`); tempa-web's session cookie ends then as well (`session_hours` from
`GET /v1/me` for a Microsoft sign-in, the refresh token's end for the others). `device_days` caps every new
refresh token at the device's login plus that many days, and a refresh after it is refused.

**Devices from before the policy** (no recorded login): their provider counts as allowed, their MFA as not
proven. A tenant that requires MFA makes them run `tempa login` again; one that only restricts providers does
not.

**No lock-out.** A change is refused with 409 and an explanation when it would refuse the very sign-in sending
it: a provider list without the platform owner's current login, or `require_mfa` while their current sign-in
did not prove MFA (sign in again with a second factor first; from a CLI device logged in before the policy:
change it in tempa-web). The home tenant must keep `entra` allowed: the installation's operators sign in to it
with Microsoft only ([Installation operators](#installation-operators-tempa-055)). The policy applies to
operators and bootstrap admins like to everyone else. Every change is audited as `tenant.settings_change` with
`details.login_policy` (which keys changed, and the policy now).

`GET /v1/me` says how the caller signed in (`login: {provider, mfa}`) and how long a web sign-in into the
tenant lasts (`session_hours`).

## MCP OAuth (TEMPA-092)

tempa-api is the OAuth authorisation server of its own MCP endpoint (`/mcp`), per the MCP authorization spec,
so claude.ai connectors, Claude Code, Codex, Gemini CLI and Copilot connect with the URL and a sign-in, without
a pasted token ([mcp-server.md](mcp-server.md#connecting)). Code: `api/tempa_api/auth/mcp_oauth.py` (tokens,
redirect rules, PKCE), `services/mcp_oauth.py` (clients, grants, codes, refresh tokens), `routes/mcp_oauth.py`
(the endpoints, the consent page, Microsoft sign-in for it), and the guard in `mcp_server.py`.

**Discovery.** Every request to `/mcp` is authenticated first (`McpAuthGuard`: an in-process
`GET /v1/mcp/auth` with the request's token and `X-Tempa-Tenant`, so exactly the API's own authentication).
Without a valid token: **401** with `WWW-Authenticate: Bearer resource_metadata="<public URL>/.well-known/oauth-protected-resource/mcp", scope="mcp offline_access"`
(and `error="invalid_token"` when a token was sent). The protected resource metadata (RFC 9728) names the
resource, `<TEMPA_PUBLIC_URL>/mcp`, and the authorisation server, `<TEMPA_PUBLIC_URL>`, whose metadata (RFC
8414) is at `/.well-known/oauth-authorization-server`. A 403 (suspended tenant, not a member of the
`X-Tempa-Tenant` asked for) is relayed as it is.

**Registration** (`POST /v1/oauth/register`, RFC 7591): public clients only. No client secret is issued and
`token_endpoint_auth_method` must be `none`; PKCE is the proof instead. Redirect URIs: `https` with a host, or
`http` to a loopback address (`localhost`, `127.0.0.1`, `[::1]`: a CLI's local listener); no fragments, no user
info, no custom schemes, at most 10. Matching is exact, except that a loopback `http` URI may come back with
another port (RFC 8252 §7.3; scheme, host, path and query must still match). Limited per client address
(`oauth_register_ip`, 10 a minute), capped at `TEMPA_MCP_MAX_CLIENTS`, and a registration nobody consented to
within a day is removed at the next registration. Registered clients live in `mcp_clients`, a global table
reachable only in the system context; operators list them (`GET /v1/operator/mcp-clients`). Audited as
`mcp.client_register` in the home tenant (nobody is signed in).

**Authorization** (`GET /v1/oauth/authorize`): `response_type=code`, PKCE `S256` required (`plain` refused),
`scope` `mcp` and/or `offline_access` (none asked: both; `mcp` is always granted), `resource` (RFC 8707) must
be the `/mcp` URL when given. An unknown client or a redirect URI it did not register is shown as an error page
and never redirected; any other error goes back to the client (`error`, `state`, `iss`). Then the person signs
in on Tempa's own pages:

1. a page naming the client offers every configured login: Microsoft (`/v1/auth/entra/start`, only for this
   flow: tempa-web and the device page have their own), Google and GitHub (`/v1/auth/<provider>/start`), the
   e-mail link and code. The validated request goes along signed (`typ: mcp_request`, 15 minutes) and lands in
   the sign-in cookie (`flow: mcp`), so nothing about it can change on the way;
2. the tenant is chosen exactly as for every login ([Choosing the tenant at sign-in](#choosing-the-tenant-at-sign-in-tempa-113)):
   an Entra directory's own tenant (with its groups' roles, synced), else `choose_tenant` (the account's only
   tenant, a choice page for several, invites, a verified domain), and a suspended tenant is refused with its
   message. A refusal shows the reason with a link back to the client (`error=access_denied`);
3. the **consent page** names the client (as it calls itself: the page says so), the account's e-mail, the
   tenant, each scope in words, and the host the browser returns to. It cannot be framed
   (`X-Frame-Options: DENY`, `frame-ancestors 'none'`) and runs no script: its Content-Security-Policy lets its
   forms go only to Tempa and the client's redirect URI ([web.md](web.md#content-security-policy-tempa-175)).
   *Allow* posts back with the sign-in cookie (signed,
   httpOnly, `SameSite=Lax`, so another site cannot post it). Only a post from Tempa's own page counts
   (TEMPA-230): `Sec-Fetch-Site: same-origin`, or, from a browser without Fetch Metadata, an `Origin` of
   Tempa's public URL; `same-site`, `cross-site`, `none` and a post with neither header are refused (403).

*Allow* creates a **grant** (`mcp_grants`, a tenant table): the person's consent to that client in that tenant,
with the authorization code's SHA-256, the PKCE challenge and the redirect URI. The browser returns to the
client with `code`, `state` and `iss` (RFC 9207). Audited as `mcp.authorize` in the tenant.

**Tokens** (`POST /v1/oauth/token`, per-address `oauth_token_ip` limit):

- `authorization_code`: the code works once, within 2 minutes, for its client, with the same `redirect_uri` and
  the `code_verifier` of its challenge; `resource`, when sent, must be the grant's. A code presented again
  revokes the grant it led to (and every token of it).
- The **access token** is Tempa-issued, HS256 with `TEMPA_TOKEN_SECRET`, issuer the public URL, `typ: mcp`,
  **audience `<TEMPA_PUBLIC_URL>/mcp`**, `TEMPA_MCP_ACCESS_TOKEN_TTL_SECONDS` (1 h). Claims `sub` (user), `tid`
  (tenant), `acc` (account), `cid` (client), `gid` (grant), `scope`.
- With `offline_access` a **refresh token** (opaque, `tmrt_…`), stored as its SHA-256 (`mcp_refresh_tokens`).
  It **rotates**: every refresh spends it and returns a new one; a spent one coming back means someone holds a
  copy, and the whole grant is revoked (`mcp.token_revoke`, `refresh token reused`; the row is locked, and
  there is no [grace window](#refresh-grace-window) here). A refresh may narrow the
  scopes, never widen them. No refresh token outlives its grant: `TEMPA_MCP_SESSION_DAYS` (30) after the
  consent, then the person signs in again. Without `offline_access` there is no refresh token and the grant
  ends with its access token.
- Refused with `invalid_grant` (400): unknown, spent, expired or revoked codes and tokens, another client's,
  a removed user, a suspended tenant (the grant stays: reactivation restores it).

**Where the token works.** Only on `/mcp`: `get_principal` accepts a `typ: mcp` token only on the MCP server's
own in-process calls (`deps.MCP_CHANNELS`: channel `mcp` for tools, `mcp-auth` for the guard, which only the
server's internal key can set), and its audience is the MCP resource. Anywhere else (`/v1/me`, `/v1/nodes`, …)
it gets 401 *"this token is for the Tempa MCP server (/mcp) only"*, and a device, user or Entra token is never
taken for one. Each use checks the grant (still active, same client and user, not expired), the user (still in
the tenant, on the same account) and the tenant (active), with the session bound to the token's `tid` before
the first query (row-level security). **Tenant-bound**: `X-Tempa-Tenant` naming another tenant gets 403;
the connection moves with `switch_tenant` ([below](#switching-an-mcp-connections-tenant-tempa-093)). Like a Google or GitHub login it is never an operator or a
bootstrap admin; roles are the user's in Tempa (for Entra, the groups' roles as synced at the sign-in).
Device tokens and Entra access tokens keep working on `/mcp` as before.

**Revocation** (`POST /v1/oauth/revoke`, RFC 7009): a refresh token or an access token with the client's
`client_id`; the grant is revoked, its refresh tokens deleted, and its access tokens stop at their next use
(`mcp.token_revoke`, `revoked by the client`). Always 200, also for an unknown token or another client's
(which changes nothing), so the endpoint tells nothing about tokens.

**Security notes.**

- Grants and refresh tokens are tenant tables under row-level security; a code or refresh token is looked up
  by its hash in a reviewed system context (it is all the client presents), and the session is then bound to
  the grant's tenant. Registered clients are global and system-only.
- The client name on the consent page is unverified (anyone can register "Claude"): the page says so and
  shows where the browser goes back to; only `https` and loopback redirect URIs exist, so a code can only be
  delivered to a host with a certificate or to the person's own machine, and PKCE binds it to the client that
  started the flow.
- Codes and refresh tokens are never logged or audited; logs name the client id, user id and tenant.
- **Login policy** ([TEMPA-067](#login-policy-tempa-067)): the sign-in for a connection is refused like any
  sign-in into the tenant (every login, Microsoft included, before the consent page and again at *Allow*). The
  grant keeps the login it was made with (`provider`, `login_mfa`), and every token request and every `/mcp`
  request checks the tenant's policy as it is then: a login it no longer allows, or no proven MFA where it now
  requires it, gets 403 on `/mcp` and `invalid_grant` at the token endpoint (nothing is revoked: allowed again,
  the connection works again). With a policy stored, a connection ends `session_hours` after the consent, like
  a web sign-in after it began, and no access or refresh token is issued past that; without one it lasts
  `TEMPA_MCP_SESSION_DAYS`.

### Switching an MCP connection's tenant (TEMPA-093)

A connection works in the tenant chosen at the consent. A person in several tenants sees their other tenants
on the consent page, unticked, and ticks the ones the connection may switch to later (#579). The grant keeps
that list (`mcp_grants.consented_tenants`, its own tenant included, only tenants the account belongs to; the
list moves with every switch). The person moves the connection with the `switch_tenant(tenant)` tool
(`POST /v1/mcp/connection/tenant`, accepted only from the MCP server with an MCP access token), without
signing in again:

1. Checked as a sign-in into the target would be: the account has a user there (`member_in`), the person
   allowed the connection there on the consent page, the tenant is active, its login policy allows the login
   the connection was made with (provider, proven MFA), and its `session_hours` (counted from the original
   consent) have not run out. Refused with 403 and the reason; nothing changes. A tenant not ticked at the
   consent needs a new connection and its consent there: the client connects again. A grant from before #579
   has no list and stays in its own tenant until the person connects again.
2. A new grant starts in the target (same client, account, login, scopes, end of the connection), the
   connection's refresh tokens move to it, and the old grant ends (`revoked_reason` *moved to tenant <id>*).
3. The access token the client holds stops at once (its grant is gone): its next request gets 401
   `invalid_token` *"this MCP connection moved to tenant <id>: renew the token (refresh)"*, the client refreshes
   (MCP clients do this on a 401), and the new access token's `tid` is the target.

**No token ever works in two tenants**: an access token names one tenant and one grant, the grant lives in that
tenant only, and the refresh token belongs to exactly one grant at a time. Audited `mcp.tenant_switch` in both
tenants (`details.from`, `to`, `grant`, `previous_grant`). The same tenant answers `switched: false`. A
connection without `offline_access` has nothing to renew with: 409, connect again and choose the tenant. A
pasted token cannot be moved: 409 with what to do instead (`X-Tempa-Tenant` for an Entra or user token,
`tempa login --tenant` for a device token).

*Why a move and not a new authorization:* an MCP client starts OAuth itself (its own PKCE verifier), so a tool
cannot send it back to Tempa's sign-in with a tenant, and a Microsoft sign-in from a mapped directory never shows
the tenant choice. Moving the grant works for every login and every client that refreshes, and keeps the checks
of a sign-in. The tool is annotated destructive, so clients ask the person before it runs.

| Endpoint | Does |
|----------|------|
| `GET /.well-known/oauth-protected-resource[/mcp]` | protected resource metadata (RFC 9728) |
| `GET /.well-known/oauth-authorization-server` | authorization server metadata (RFC 8414) |
| `POST /v1/oauth/register` | dynamic client registration (RFC 7591), JSON |
| `GET /v1/oauth/authorize` | the authorization request; the sign-in pages follow |
| `GET /v1/auth/entra/start`, `GET /v1/auth/entra/callback` | Microsoft sign-in for an MCP connection (`mcp` only; register the callback in the app registration, [operations.md](operations.md#mcp-oauth-tempa-092)) |
| `POST /v1/auth/mcp/consent` | form `decision`: `allow` or `deny` |
| `POST /v1/oauth/token` | `authorization_code` or `refresh_token`, form-encoded, `client_id` always |
| `POST /v1/oauth/revoke` | `token`, `client_id` (RFC 7009) |
| `POST /v1/mcp/connection/tenant` | `{"tenant": id}`: move the connection (the `switch_tenant` tool; MCP access tokens only) |
| `GET /v1/mcp/auth` | the guard's check (internal; answers anyone as `/v1/me` would, without MCP tokens) |
| `GET /v1/operator/mcp-clients` | operators: the registered clients |

## Signing in to MCP servers yourself (TEMPA-283)

An MCP endpoint with `auth: per-user` ([config.md](config.md), `mcp/<name>.yaml`) is reached with **each
person's own sign-in** to that server, not with a shared key, so the server shows a developer exactly what they
may see there. The first one is the second brain (Atlas, an Outline instance behind Entra SSO): two people with
different Atlas rights get different `list_collections` results through the same endpoint. Here Tempa is the
OAuth **client** (the section above is Tempa as the authorization server); tempa-api brokers it, so a person
connects once, not per device or harness. Nothing is server-specific: any MCP server that follows the MCP
authorization spec works (Linear, Notion, a client's own).

1. **Discovery.** The protected resource metadata of the endpoint's url (RFC 9728, with its path, then the
   root), which must be on the endpoint's origin and name an authorization server; then that server's metadata
   (RFC 8414, then OpenID discovery), which must name itself as issuer, use https endpoints and support PKCE
   with S256 (else 422 with the reason).
2. **Registration**, once per tenant and authorization server: dynamic client registration (RFC 7591) as
   "Tempa", redirect URI `<TEMPA_PUBLIC_URL>/v1/connections/callback`, a confidential client
   (`client_secret_post` or `_basic`) where the server allows one; the secret is envelope-encrypted like a
   tenant secret. A server without a registration endpoint is refused for now (pre-registered clients are a
   follow-up).
3. **Connecting** is the authorization code flow with PKCE S256 and `resource` (RFC 8707), scope the
   endpoint's `scope` (default `read`). It starts in a browser where the person is signed in: tempa-web's
   **Connect** (Me, **MCP servers**) or the `tempa login` confirmation page. The flow is bound to the person
   (its row) and to the browser: a random cookie (`tempa_connect`, httpOnly, SameSite=Lax, path
   `/v1/connections/callback`, ten minutes) whose sha256 the flow keeps. The callback refuses a state it does not
   know, an expired or used one (single use: a replayed state or code finds it used), and a browser without the
   matching cookie (403; the flow stays usable for the browser that started it). So someone who starts a
   connect as themselves and gets a colleague to consent at the server cannot attach the colleague's account to
   their own Tempa user.
4. **Tokens.** The refresh token and the current access token are envelope-encrypted with the tenant, the user
   and the endpoint as AAD (`mcp_user_connections`), never returned, logged or audited. `POST /v1/mcp/session`
   for a per-user endpoint gives the person's own device the access token as `Authorization: Bearer`, with
   `expires_in` until shortly before it ends; tempa-api renews it with the refresh token (keeping the rotated
   one) when it has less than two minutes left, or at once with `"refresh": true` (the proxy sends that after a
   401 from the server). Renewals of one person's sign-in are serialised (`FOR UPDATE`), so two devices never
   spend the same refresh token. The token is only handed out for the origin the server's metadata named: an
   endpoint whose url moved to another host needs a reconnect (as TEMPA-220 for shared credentials). A
   per-user endpoint never gets a shared credential (`mcp_credential:<name>` or `TEMPA_MCP_CREDENTIALS`), even
   when one exists for the same name.
5. **Not connected** (or "needs reconnect"): `POST /v1/mcp/session` answers **428** with `connect_url`
   (tempa-web's Me, MCP servers, with the endpoint) and a `detail` that says the same with the link, so an
   older CLI shows it as the reason it cannot reach the endpoint. A refresh the server refuses
   (`invalid_grant`, revoked in Atlas, the person left Entra) marks the connection "needs reconnect"
   (`mcp.sign_in_refresh_failed`); a server that cannot be reached is 503 and changes nothing.
6. **Ending it.** Disconnect (`DELETE /v1/me/connections/{endpoint}`), or the person loses their last role in
   the tenant (revoked by an admin, or by their partner): the refresh token is revoked at the server when it
   offers revocation (RFC 7009), the row is deleted and `mcp.sign_in_disconnect` recorded. Deleting the user
   (or the tenant) deletes the rows with it.

At `tempa login` the confirmation page (TEMPA-211) shows **Also connect <endpoint>**, ticked, when the
person's profile (their default team, no repo) has per-user endpoints they have not connected. **Connect this
device** then goes straight on to the first server's sign-in (a page that refreshes to it, so the page's
`form-action` policy does not need to name the server) and from there to the next, ending on one **All set**
page. Unticked, nothing else happens.

| Endpoint | Who | Does |
|----------|-----|------|
| `GET /v1/me/connections` | anyone signed in, their own | the per-user endpoints of their profile and every sign-in they have: `endpoint`, `description`, `origin`, `status` (`not_connected`, `connected`, `needs_reconnect`), `connected_at`, `last_used_at`, `failed_at`, `scope`, `in_profile`, `connect_url` (tempa-web, to connect); never a token |
| `POST /v1/me/connections/{endpoint}/start` | anyone signed in, not with a device token (403) | `{"binding_hash": sha256 hex of the browser's cookie}` → `{"authorize_url"}`; 422 for an endpoint that is not per-user or a server that does not follow the spec, 503 when the secret store is off or the server cannot be reached |
| `GET /v1/connections/callback` | the browser | the authorization server's return; to tempa-web's MCP servers page (`?connected=<endpoint>`), or on in the `tempa login` chain |
| `DELETE /v1/me/connections/{endpoint}` | anyone signed in, their own | disconnect; 404 when not connected |
| `GET /v1/tenant/connections` | platform owners of the whole tenant | per endpoint how many people are connected and how many need a reconnect; counts only |

Needs the secret store (`TEMPA_SECRETS_KEK`); `python -m tempa_api.secret_store rewrap` re-wraps these tokens
too after a KEK rotation. tempa-api calls the servers with the egress rule of Git sources (https on 443, a public
host, every resolved address public and pinned, no redirects).

## Roles

Roles are bound to a node in the tree and apply to its whole subtree. A role (a `members` row) has a
**source**, and the same role can come from more than one (TEMPA-064, migration `0009`):

| Source | Where it comes from | Who changes it |
|--------|---------------------|----------------|
| `config` | an Entra group mapped in the config repo (`groups:` in `tenant.yaml` and `node.yaml`) | the config/Entra sync: every Entra login replaces the person's `config` rows from the groups in their token, so removing someone from a group removes the role at their next request. Tempa never revokes these (409, *"... from the config repo ... change the group mapping in the config repo or the group's members in Entra"*) |
| `manual` | granted in Tempa: by an admin, or by an invite the person accepted | admins, in the People view, the API or MCP (below). The Entra sync never touches them |
| `demo` | the dev-only demo users ([demo.md](demo.md)) | the demo |
| `partner` | the tenant's partner gave one of its own people the role ([Partner tenants](#partner-tenants-tempa-168)) | the partner's admins, and the tenant's own admins like a `manual` role (`?source=partner`); an operator detaching the client ends them all |

| Role | Can |
|------|-----|
| `platform_owner` | everything, including config rollback, the kill list, config drafts (`config.edit`, `config.publish`, TEMPA-084; on the tenant node) and, on the tenant node, the tenant's settings (`tenant.settings`), its verified e-mail domains (`domain.manage`, [below](#verified-domains-and-joining-by-e-mail-domain)), its secrets (`tenant.secrets`, [below](#tenant-secrets)), its config tokens for CI (`config.tokens`), the export of all its data (`tenant.export`, `GET /v1/tenant/export`), the evidence report (`evidence.read`, TEMPA-288) and the decision trails (`decision_trail.read`, #678) |
| `node_admin` | read the subtree (tree, profiles, audit, KPIs, devices, config, members), revoke devices, engage and release a kill switch on the subtree's nodes (`config.kill_switch`, TEMPA-091), approve config drafts whose changes lie in the subtree (`config.approve`, TEMPA-088), and grant, revoke and invite roles in the subtree up to `node_admin` (`member.write`), except `standards_owner`: that role writes content in drafts, which a node admin cannot, so a platform owner gives it (TEMPA-280) |
| `team_lead` | read the subtree's tree, profiles, KPIs, devices, config and members; approve config drafts whose changes lie in the subtree (`config.approve`, TEMPA-088) |
| `standards_owner` | read the subtree's tree, profiles and config; approve config drafts whose changes lie in the subtree (`config.approve`, TEMPA-088; bound on the tenant node for drafts that change standards and other assets), never a draft they changed; and, bound on the tenant node, write content in drafts (`config.edit_content`, TEMPA-280, [below](#standards-owners-write-content-in-drafts-tempa-280)) |
| `auditor` | read the subtree's tree, profiles, audit log, KPIs, config and members; bound on the tenant node, also read the evidence report (`evidence.read`, TEMPA-288, the evidence module's documentation) and the decision trails (`decision_trail.read`, #678, [telemetry.md](telemetry.md#decision-trail-678)). Not the full data export or the tenant's whole audit chain (`tenant.export`) |
| `developer` | no admin access; gets profiles through the CLI |
| `partner_admin` | only in a partner tenant, on the tenant node: manage the tenant's client tenants (`partner.manage`, [Partner tenants](#partner-tenants-tempa-168)); nothing else. Platform owners hold `partner.manage` too |

A group binding with `default: true` also makes the node the member's default team, used for repos that are
not in the registry and for directories that are not git repos. Someone without a config default gets the
first node they are given a manual role on as their default team (a config default always wins), so people
who only have Tempa-managed roles still resolve unregistered repos.

Every admin endpoint checks the caller's scope: list endpoints only return what lies inside the caller's
subtrees, and asking for a node outside them returns 403.

**Device tokens are scoped down (TEMPA-238).** A token on a laptop (`tempa login`) can be stolen or phished, so
it never gets `tenant.secrets`, `member.write`, `tenant.settings`, `domain.manage`, `tenant.export` or
`evidence.read` (the evidence report, TEMPA-288: it needed `tenant.export` before, so it stays in the browser) or
`decision_trail.read` (the decision trails, #678),
whatever the person's roles (`auth/principal.py: DEVICE_WITHHELD`), and is never an operator (as before). Those routes
answer a device token 403 *"A device login (tempa login) cannot use <permission>: do this in Tempa in your
browser, signed in with your own account."*; the same person signed in in tempa-web (or an Entra access token)
still has them. Everything a coding agent and the CLI use stays: profile, decide, telemetry, MCP sessions, the
config commands (`config.edit`, `config.publish`), `tempa config token` (its own permission `config.tokens`,
platform owners: a config token can do no more than the device itself), the partner's `tempa library publish
--partner` (`partner.manage`), and reading members, devices, the audit log and KPIs. There is no step-up for a
device: administration happens in the browser.

`partner.manage` stays on a device for the partner's packs and for listing its clients, but the routes that
reach into a client refuse a device token with 403 (#578, `services/partners.py: require_partner_in_browser`):
a client's export, giving and taking partner access, suspend and reactivate, the client's plan (read and
change) and the partner's billing (`GET /v1/partner/billing`, `PUT …/clients/{id}/billing`). Otherwise a stolen
laptop token of a partner admin could export every client or give itself a role in it.

### Standards owners write content in drafts (TEMPA-280)

`config.edit_content` lets a standards owner own the content they approve, without the rest of
`config.edit`. It is checked on the tenant node, where standards and the other assets live: a standards
owner bound on an opco or team neither writes nor approves them (a draft that changes an asset is the
tenant's level, [config.md](config.md#approvals-tempa-088)). Platform owners hold it too.

| They may | They may not (403) |
|----------|--------------------|
| start a draft (`POST /v1/config/drafts`) | change the tree, a node's settings or `tenant.yaml` (the tree editor and those files need `config.edit`) |
| create, change, rename and delete standards, skills, commands and subagents (`POST …/assets` with those kinds) | change an MCP endpoint (`kind: mcp`) |
| put, delete and rename files under `standards/`, `skills/`, `commands/` and `agents/` | any other file: nodes, `tenant.yaml`, `policies/`, `mcp/`, `steps.yaml`, `packs/` |
| rebase a draft (it adds no change of its own) | rename or force-delete an asset a node names (that rewrites the node's setting), or **add an asset to a node** (a tree operation) |
| discard a draft they started | discard someone else's draft; upload a config package; subscribe to a library pack |
| approve someone else's draft at their level (`config.approve`) | approve a draft they changed; publish or open a pull request (`config.publish`) |

The refusal says what was refused and that a platform owner makes that change: *"You may change only
standards, skills, commands and subagents in a draft, not … Ask a platform owner to make that change."*
A rule that adds an asset to a node changes what developers get on that node, so it stays with the tree's
editors: a standards owner writes the asset, a platform owner adds it to a node. Because a role may only be
handed out by someone who holds all its permissions, node admins do not grant `standards_owner`; platform
owners do. A device login (`tempa login`) keeps `config.edit_content`, like
`config.edit`, so the MCP draft tools work from the CLI.

### Managing roles in Tempa

A company without Entra (or an admin who does not want a group per role) gives people roles in Tempa itself
(code in `api/tempa_api/services/memberships.py`, routes in `routes/members.py`):

| Endpoint | Does | Needs |
|----------|------|-------|
| `GET /v1/nodes/{id}/members` | the people with a role on this node itself (roles on ancestors are not repeated), each role with its source; the node's pending invites; `assignable_roles`, the roles the caller may hand out here | `member.read` on the node |
| `POST /v1/nodes/{id}/members` `{"email" or "user_id", "role"}` | grant a `manual` role to someone who has signed in to the tenant before (else 404: invite them). Idempotent: `changed` is false when they had it | may assign the role (below) |
| `DELETE /v1/nodes/{id}/members/{user_id}/roles/{role}[?source=partner]` | revoke a `manual` role (or, with `source=partner`, one the tenant's partner gave, TEMPA-168); a `config` role answers 409, none 404 | may assign the role |
| `POST /v1/nodes/{id}/invitations` `{"email", "role"}` | invite an address ([Invites](#invites)); 201 with the invitation, `delivered` and `accept_url` | may assign the role |
| `POST /v1/invitations/{id}/revoke` | withdraw a pending invite (409 when it is no longer pending) | may assign the invite's role on its node |
| `POST /v1/invitations/accept` `{"token"}` | accept an invite as the signed-in person | signed in to the invite's tenant |

**Who may assign a role** (`Principal.may_assign(role, path)`), for granting, revoking and inviting alike:
the caller needs `member.write` on the node (a role there or on an ancestor), and the role's permissions must
all be ones the caller holds on that node. So a `platform_owner` may hand out anything anywhere in the tenant;
a `node_admin` works only inside their subtree and up to `node_admin` (never `platform_owner`, and never on a
node above or beside theirs); team leads, standards owners, auditors and developers may not. A refusal says
which: *"outside your part of the tree"* or *"you cannot hand out platform_owner on team-data: it would give
more than your own roles there"*. The same rule applies to revoking, so a node admin cannot take away a role
they could not have given. One exception keeps auditors assignable (TEMPA-288): `evidence.read` (and `decision_trail.read`, #678) is checked on
the tenant node only, so below the tenant node it does not count (`principal.TENANT_NODE_ONLY`). A node admin
still gives `auditor` on their opco or team, but a node admin bound on the tenant node does not make an auditor
of the whole tenant (who would read the evidence report); a platform owner does. The test matrix is in
`api/tests/test_memberships.py`.

All of it is tenant-scoped: `members` rows are visible through their user and node, `invitations` has its own
tenant column and row-level security policy, users are looked up by e-mail inside the caller's tenant only,
and the same address in another tenant is another user.

### Invites

An admin invites an e-mail address to a node with a role. The `invitations` row holds the address
(lower-cased), node, role, who invited, status (`pending`, `accepted`, `revoked`, `expired`) and expiry
(`TEMPA_INVITATION_TTL_DAYS`, 7 days). The token (`tinv_` + 32 random bytes) is stored only as its SHA-256:
the database, the audit log and the API log never hold it (the access log redacts `invite=` and the other
sign-in values in query strings, [operations.md](operations.md#logging)). Inviting the same address to the same node and
role again replaces the pending invite (the old link stops working, `details.replaces` in the audit log).

An invite is accepted, once, in one of two ways:

- **At sign-in, with a verified e-mail.** `sign_in` accepts every pending, unexpired invite of the tenant for
  the address, when the identity's e-mail counts as verified: the provider verified it when the identity was
  created and it has not changed since (the [linking rule](#accounts-identities-and-memberships)). An
  unverified e-mail never accepts anything (fail closed); Entra, demo and devtools logins never verify, so
  this path is for Google and GitHub (TEMPA-062) and the e-mail link (TEMPA-063).
- **With the link.** `<TEMPA_WEB_URL>/invite/<token>` (tempa-web, [web.md](web.md#invites)) runs the normal
  sign-in, shows what the invite is (`POST /v1/invitations/preview` `{"token"}`: organisation, inviter, role
  and node, the invited address, expiry; no sign-in needed, rate limited per address, TEMPA-222) and then
  `POST /v1/invitations/accept` `{"token", "confirm_mismatch"?}`. The token selects its tenant: someone signed
  in to another tenant joins the invite's ([One person in several
  tenants](#one-person-in-several-tenants)). The answer names the tenant and its name; tempa-web does not
  switch the session there, it offers *Switch to <organisation>*. An unknown token answers 404; used,
  withdrawn and expired invites answer 410. Until the invite is accepted, a sign-in that entered the tenant
  only through the link is pending and refused everywhere else (TEMPA-216, below).
- **The invited address (TEMPA-222).** Accepted at once when it is the address of this sign-in, or of a login
  of the person's account whose provider verified it. Otherwise a `developer` invite needs the person's
  explicit confirmation (`confirm_mismatch: true`; 409 without it: tempa-web shows *"This invite was sent to
  <address>, and you are signed in as <address>"*), and any higher role is refused (403): only the invited
  address can accept it, so the person asks the inviter to invite their own address. Before TEMPA-222 the
  token alone was enough, whatever the address. tempa-web sends a pending invite only with a sign-in started
  for it (`next=/invite`), never with an unrelated one.

Accepting gives the person the role as a `manual` membership and marks the invite accepted; the audit log
records `member.invite_accept` (with `via: token` or `via: verified_email`) and `member.grant`. Removing a
node from the config repo removes its manual roles and invites with it.

### Verified domains and joining by e-mail domain

A company verifies its e-mail domain once, and its people join the tenant when they sign in, without an
invite each (TEMPA-065, code in `api/tempa_api/services/domains.py`, routes in `routes/domains.py`, tables
`tenant_domains` and `join_requests` from migration `0012`).

**Claiming and verifying** (platform owners: `domain.manage` on the tenant node):

1. Add the domain (`acme.com`). It is stored lower-case and in IDNA form (`bücher.de` →
   `xn--bcher-kva.de`). Public mail domains (gmail.com, outlook.com, hotmail.com, icloud.com, yahoo.com,
   proton.me and similar, `PUBLIC_MAIL_DOMAINS`) are refused (422): anyone can have an address there.
2. Tempa gives it a random token. Publish a DNS TXT record **`_tempa-verification.<domain>`** with the value
   **`tempa-verification=<token>`** (the domain's list in tempa-web shows both).
3. **Verify now** looks the record up (dnspython, `TEMPA_DNS_TIMEOUT_SECONDS`, 5 by default, optionally
   against `TEMPA_DNS_NAMESERVERS`). The answer's `check.result` is `match` (the domain becomes `verified`,
   `domain.verify` in the audit log), `missing` (no TXT record at that name), `mismatch` (TXT records, none
   with the value) or `error` (timeout, no resolver answered). A failed lookup never verifies anything.
4. **The periodic recheck** (every `TEMPA_DOMAIN_RECHECK_HOURS`, 24 by default; 0 turns it off) checks each
   verified domain again. When the record is gone (`missing` or `mismatch`) the domain becomes `lapsed`
   (`domain.lapse`, actor `tempa (domain recheck)`) and nobody joins through it until it is verified again.
   A lookup that fails changes nothing, unless the domain has had no successful check for 7 days: then it
   lapses too. Verify now applies the same rule. Each API replica runs the recheck; a replica claims due
   domains (`FOR UPDATE SKIP LOCKED`, moving their `checked_at`) so they are checked once.

**One tenant per domain.** A domain is verified by at most one tenant on the installation: several tenants
may claim it (each with its own token), the first to verify gets it, and a second claim or verification
answers **409** (*"... is verified by another Tempa tenant"*, without naming it). The check is a reviewed
system-context lookup that answers yes or no (`verified_elsewhere`); underneath, a partial unique index
(`uq_tenant_domains_verified`) refuses a second verified row even in a race. Removing the domain frees it.

**Join policy** per domain (`PATCH /v1/tenant/domains/{domain}`, `domain.policy_change`):

| Policy | A sign-in with a provider-verified address at the domain |
|--------|-----------------------------------------------------------|
| `off` (default) | nothing: invite people instead |
| `join` | the person gets `developer` on the domain's default node, as a `manual` role (`member.domain_join` and `member.grant`) |
| `approval` | a join request to the default node (`member.join_request`); a `member.write` holder on that node approves (`developer` there, `member.join_approve` and `member.grant`) or denies it (`member.join_deny`) |

Joining needs a default node (422 without one); a node removed from the config repo clears it, which stops
joining. The policy applies in `sign_in`, right after invites, and only when all of these hold (fail closed):

- the identity's e-mail counts as **verified by the login provider** (the [linking
  rule](#accounts-identities-and-memberships): verified when the identity was created and unchanged since);
- its domain is exactly a `verified` domain of the tenant being signed into (no subdomains: `eu.acme.com` is
  its own domain);
- for a **Google** login, its `hd` claim (the Google Workspace domain that manages the account) is that domain
  (TEMPA-062, `domain_join_allowed`): a personal Google account can carry a verified address at a company's
  domain (created with it, perhaps by someone who has since left), and only `hd` says the company manages it;
- the person has no role in the tenant yet (an invite accepted at the same sign-in wins);
- the person has not joined or asked before: one `join_requests` row per person and tenant, so a revoked
  role or a denied request is not undone by the next sign-in (invite them to give access again).

**Nobody gets in before they are admitted (TEMPA-216).** A sign-in that reaches a tenant only through its
verified domain or through an invite link (not a membership, not its own Entra directory) creates a *pending*
user (`users.pending_since`, migration `0048`) unless it accepted an invite or joined at once. A pending user
holds no role and every route answers 403 with why: *"Your request to join <org> is waiting for an admin's
approval."*, *"… was declined. Ask one of its admins for an invite."*, or *"Accept your invite to <org>
first"*. The sign-in itself gets no tokens: tempa-web shows *"Request sent"* (`join_pending`) or the decline
(`join_denied`), the device page says *"Request sent"* and refuses the code, an MCP connection is refused.
Only tempa-web keeps a sign-in through an invite link, so its `/invite` page can accept the invite
(`POST /v1/invitations/accept` is the one route a pending user may call). The first role (an approved join, an
accepted invite, a grant) admits the person (`memberships.add_manual` clears `pending_since`). Users from
before 0048 with a pending or denied join request and no role became pending; someone who followed an invite
link for another address and never accepted it before 0048 cannot be told apart from a role-less member and
keeps access.

**Entra only with `xms_edov`.** An Entra e-mail counts as verified only under the [`xms_edov`
rule](#verified-e-mail-for-entra-xms_edov) (TEMPA-061), so domain joining applies to an Entra sign-in only
then: typically someone from a customer's directory that no tenant claims, whose company verified its domain
in Tempa. A tenant that maps its Entra directory already gets that directory's people (and their roles
through groups in the config repo). Domain joining is mainly for Google, GitHub and e-mail-link sign-ins
(TEMPA-062, TEMPA-063). A Google, GitHub or unassigned-directory Microsoft login that belongs to no tenant
yet enters the tenant that verified its address's domain, when that domain lets people join ([Google and
GitHub](#google-and-github-tempa-062)); a tenant asked for at sign-in may be joined the same way ([Choosing
the tenant at sign-in](#choosing-the-tenant-at-sign-in-tempa-113)).

| Endpoint | Does | Needs |
|----------|------|-------|
| `GET /v1/tenant/domains` | the tenant's domains: status, the TXT record, join policy, default node, last check; `recheck_hours` | `domain.manage` on the tenant node |
| `POST /v1/tenant/domains` `{"domain"}` | claim a domain; 201 with its record. 409 when the tenant has it or another tenant verified it, 422 for a public mail domain | same |
| `POST /v1/tenant/domains/{domain}/verify` | look the record up now; `{"domain", "check": {"result", "detail"}}`; 409 when another tenant holds it | same |
| `PATCH /v1/tenant/domains/{domain}` `{"join_policy"?, "default_node"?}` | the join policy and the node people join | same |
| `DELETE /v1/tenant/domains/{domain}` | remove the domain (`domain.remove`); roles people got through it stay | same |
| `GET /v1/join-requests` | pending join requests on nodes where the caller may hand out `developer` | `member.write` on some node |
| `POST /v1/join-requests/{id}/approve`, `.../deny` | decide one; 409 when it is no longer pending | may assign `developer` on the request's node |

Both tables are tenant-scoped (tenant column, row-level security policy `tenant_isolation`, forced): a tenant
never sees another's domains or join requests. The token is stored as is: it is public once it is in DNS, and
it only proves control of the DNS of the tenant that holds it.

### Tenant secrets

A tenant's credentials (TEMPA-053): Git tokens, SSH deploy keys, the webhook secret and MCP upstream headers,
envelope-encrypted per secret ([operations.md](operations.md#tenant-secrets-tempa-053) has the KEK and the
rotation runbook). Platform owners of the tenant (`tenant.secrets` on the tenant node) manage them; values are
**write-only**: no response, log line or audit entry ever contains one, and list queries never read the value
columns.

| Name | Value | Used for |
|------|-------|----------|
| `git_token` (or `git_token:<label>`) | `{"value": "<token>"}` | reading the tenant's config repo: a `github` source's GitHub client, or a `git` source's HTTPS token (TEMPA-079, [config.md](config.md#git-sources-any-git-url-tempa-079)) |
| `git_ssh_key` (or `:<label>`) | `{"value": "<OpenSSH or PEM private key>"}`, or generated | a read-only deploy key for a `git` source's SSH URL (TEMPA-079) |
| `webhook_secret` | `{"value": "<at least 16 characters>"}` | verifying the tenant's config webhooks: GitHub's signature, and the generic `POST /v1/config/webhook/git/{tenant}` (TEMPA-079) |
| `mcp_credential:<endpoint>` | `{"headers": {"Authorization": "Bearer …"}, "origin": "https://mcp.example.com"}` | the headers `POST /v1/mcp/session` hands the local `tempa mcp` proxy for that endpoint, only while its url is on `origin` (TEMPA-220; left out: the origin of the endpoint's url when the secret is set) |
| `audit_webhook_secret` | `{"value": "<at least 16 characters>"}` | signing the audit log forwarded to a webhook (TEMPA-133, [audit.md](audit.md#forwarding-tempa-133)) |
| `audit_otlp_credential` | `{"headers": {"Authorization": "…"}}` | the headers sent with the audit log to an OTLP logs endpoint (TEMPA-133) |

| Endpoint | What | Who |
|----------|------|-----|
| `GET /v1/tenant/secrets` | metadata: name, kind, `has_value`, created by and at, `rotated_at`, `last_used_at`, `kek_id`, `needs_rewrap`, and for an SSH key `public_key` and `fingerprint`; `store` (enabled, provider, active KEK id); for the home tenant `environment_fallback`, the names the environment provides | `tenant.secrets` on the tenant node |
| `PUT /v1/tenant/secrets/{name}` | store or replace (an `mcp_credential` shows its `allowed_origin`) (`secret.set`, `details.replaced`); 422 for a bad name or value (the message never repeats the value), 503 while the store is off | same |
| `POST /v1/tenant/secrets/{name}/generate` | a new Ed25519 key pair for a `git_ssh_key` name (`secret.generate`, with the fingerprint); only the public key is returned | same |
| `DELETE /v1/tenant/secrets/{name}` | remove (`secret.delete`); 404 when there is none | same |

**Precedence** where a secret is used: the tenant's secret, else for the home tenant only the installation's
environment variable, else nothing. For MCP credentials this means another tenant no longer receives
`TEMPA_MCP_CREDENTIALS` for an endpoint of the same name: it needs its own `mcp_credential:<endpoint>`.
The same holds for the config source (TEMPA-079): `git_token` before `TEMPA_GITHUB_TOKEN` and `webhook_secret`
before `TEMPA_GITHUB_WEBHOOK_SECRET`, the environment for the home tenant only; a `git` source never uses the
installation's credentials.

**MCP credentials are bound to an address** (TEMPA-220). The endpoint's url comes from `mcp/<name>.yaml`,
which any config editor, draft or push can change, so a credential is only handed out while the url is on the
origin it was set for (`allowed_origin`); otherwise `POST /v1/mcp/session` answers 409 (naming both origins)
and the proxy gets no headers. A draft or upload check that moves such a url gets a warning. A credential set
before TEMPA-220 (no `allowed_origin`), and the installation's `TEMPA_MCP_CREDENTIALS`, are only handed out
for the url the tenant's `mcp_urls` platform setting gives the endpoint (for the home tenant
`TEMPA_MCP_URLS`); set such a credential again to bind it.
`tenant_secrets` is a tenant table (forced `tenant_isolation` policy); the tenant export lists the secrets'
metadata and never their encrypted values or data keys, and deleting a tenant deletes its secrets.

### Outgoing mail

`api/tempa_api/mail.py` is a small interface (`MailTransport.send(OutgoingMail, sender)`) with transports
chosen by `TEMPA_MAIL_TRANSPORT`:

- `none` (the default): nothing is sent. The invite answer carries `accept_url`, shown to the inviting admin
  once (the UI offers to copy it, MCP returns it), to share with the person themselves.
- `console` (development): the whole mail, link included, goes to the API log at INFO (logger `tempa.mail`).
  That line is the only one that holds the link; the invite's own log line names the invitation id only.
- `smtp` (TEMPA-063): a relay (`TEMPA_SMTP_*`, [operations.md](operations.md#outgoing-mail-smtp-tempa-063)),
  STARTTLS required by default (never a fallback to clear text) or implicit TLS, the server's certificate
  verified, one connection per mail with a timeout. The password and the content are never logged; a failure
  names the relay and the error type only. With SMTP the e-mail sign-in is offered
  ([above](#e-mail-link-and-code-tempa-063)).
- `graph` (TEMPA-196, what Devleaps uses): Microsoft Graph, app-only, as one real mailbox
  (`TEMPA_GRAPH_*`, [operations.md](operations.md#outgoing-mail-microsoft-graph-tempa-196)). A
  client-credentials token from `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token` (scope
  `https://graph.microsoft.com/.default`), kept in memory until five minutes before it expires and shared by
  concurrent mails, then `POST https://graph.microsoft.com/v1.0/users/<mailbox>/sendMail` with the plain-text
  body, `saveToSentItems: false` and `X-Auto-Response-Suppress: All` (Graph only takes `X-` headers, so this
  stands in for SMTP's `Auto-Submitted`). The mailbox is the address in `TEMPA_MAIL_FROM`; a display name in
  it is ignored, recipients see the mailbox's own display name. A 401 drops the cached token, so the next mail
  fetches a new one. The secret, the token and the content are never logged; a failure names the step
  (`token`, `sendMail`), Graph's status and its error code (`ErrorAccessDenied`, or Entra's `invalid_client
  AADSTS7000215`) only, never Graph's message, which may echo what was sent. With Graph the e-mail sign-in is
  offered as with SMTP. The app registration is restricted to the one mailbox by an Exchange application access
  policy, so a leaked secret cannot send as anyone else.

tempa-api refuses to start with half a configuration of the chosen transport; it never falls back to the
console or to no mail. When a transport fails, the invite is still created and the link returned. Tests never
send mail: they use `none`, `console`, a recording transport through the `get_mail_transport` dependency, the
SMTP transport against a fake server on localhost, or the Graph transport against a fake Graph behind an
`httpx.MockTransport` (`api/tests/test_graph_mail.py`).

## CLI: device authorization

`tempa login` runs the OAuth 2.0 device authorization grant (RFC 8628) with tempa-api as the authorisation
server:

1. The CLI calls `POST /v1/device/code` (form fields `device_name`, `os`, and `tenant` with
   `tempa login --tenant`) and shows the user code and `https://tempa.devleaps.nl/device`.
2. The developer opens that page, enters the code (a code that asked for a tenant first shows *"Connecting
   <device> to <tenant>"*, [Choosing the tenant at sign-in](#choosing-the-tenant-at-sign-in-tempa-113)) and
   signs in with Entra (authorization code flow with
   PKCE and a nonce, through the `tempa-api` app registration as a confidential client, redirect URI
   `https://tempa.devleaps.nl/device/callback`). The sign-in syncs their roles like any other login and
   binds the pending authorization to them and to their tenant (until then it has none; a sign-in from a
   directory without a tenant enters the account's tenant as in [the order](#choosing-the-tenant-at-sign-in-tempa-113),
   else gets 403 and the code stays pending). With Google or GitHub configured the page
   first offers a button per login; Google and GitHub run through tempa-api's own sign-in ([Google and
   GitHub](#google-and-github-tempa-062)), choose the tenant the same way as for tempa-web (a person in
   several tenants picks one; none: *"You are not part of a Tempa organisation yet"*, the code stays
   pending) and then go on exactly like Entra.
3. **Confirmation (TEMPA-211).** A sign-in does not approve the device by itself. It ends on a confirmation
   page: *"Connect <device> (<os>) to <tenant>?"*, the code, the address that asked for the code
   (`POST /v1/device/code`) and when, and the warning *"Only continue if you just ran `tempa login`
   yourself"*. Only **Connect this device** (a POST to `/device/confirm` from that page) approves it;
   **Cancel** refuses it (the CLI gets `access_denied`). The requesting address is kept only until then.
4. The CLI polls `POST /v1/device/token` (`grant_type=urn:ietf:params:oauth:grant-type:device_code`) and
   gets `authorization_pending`, `slow_down` (the interval grows by 5 s), `expired_token`, `access_denied`,
   or the tokens. Device codes live 10 minutes and work once. With `tenant=<id>` (`tempa login --tenant`) the
   device is logged in to that tenant of the person instead of the sign-in's own
   ([One person in several tenants](#one-person-in-several-tenants)).

**Another site cannot connect its device as you (TEMPA-211).** Without these checks a page could auto-post
the attacker's code to `/device`, or link to `/v1/auth/github/start?device=<code>`, and a provider that
skips consent (GitHub for an app already authorised, Entra single sign-on) would approve the attacker's
device as the visitor. So:

- `POST /device`, `POST /device/confirm` and `/v1/auth/<provider>/start` with `device` or `mcp` refuse a
  request the browser marks `Sec-Fetch-Site: cross-site` (403, *"Another website tried to connect a device
  in your name"*). The e-mail sign-in's forms already did (TEMPA-063).
- Entering a code on `/device` binds it to that browser: a signed, httpOnly, SameSite=Lax cookie
  `tempa_device` (path `/`, as long as the code lives). A device sign-in starts (`/v1/auth/*/start`,
  `POST /v1/auth/email/start`), comes back from Microsoft (`/device/callback`) and is confirmed only in that
  browser; elsewhere the page says the sign-in was not started there and the code stays pending.
- The confirmation's POST carries a one-time token (stored hashed, `device_authorizations.confirm_hash`)
  that only the page of the sign-in shows: someone else who entered the same code cannot confirm another
  person's sign-in.
- Microsoft sign-in always asks which account (`prompt=select_account`); Google does as well.

Nobody is signed in on these endpoints yet, so they are rate limited per client address (TEMPA-056): device
codes, token requests (polling and refresh) and the `/device` pages each have a bucket per address, taken from
`X-Forwarded-For` behind the ingress. Over the limit they answer 429 with `Retry-After`; a token poll gets
`slow_down` in the body as well, so the CLI keeps polling, slower. Limits and the proxy assumption are in
[operations.md](operations.md#rate-limits-tempa-056).

| Token | What |
|-------|------|
| Access token | HS256 JWT, 1 hour, issuer `https://tempa.devleaps.nl`, audience `tempa`, `typ: device`, claims `sub` (user), `dev` (device), `tid` (tenant). Every request also checks that the device exists and is not revoked. |
| Refresh token | opaque `trt_…`, stored as a hash, 90 days, rotated on every use (`grant_type=refresh_token`). Presenting an already-used one drops every refresh token of that device, except just after the rotation ([Refresh grace window](#refresh-grace-window)). |

Admins with `device.revoke` on the owner's default team (`node_admin`, `platform_owner`) revoke a device
with `POST /v1/devices/{id}/revoke`. Everyone signed in sees their own devices with `GET /v1/me/devices`
(TEMPA-277: name, OS, harness, CLI version with `update_available` and `cli_status`, last seen and `stale`,
and `config`: `in_sync` when the last heartbeat named the live version or a staged rollout's, `behind`, or
`unknown`) and revokes one of them with `POST /v1/me/devices/{id}/revoke`, from tempa-web's **My devices**,
the CLI's own device token or the MCP tools `list_my_devices` and `revoke_my_device`. A device that is not the
caller's answers 404, whoever's it is; a config token gets 403. From then on its access token gets 401 with
*"This device was revoked on <date>. Run 'tempa login' to connect it again."* and its refresh tokens are
gone. Device logins (`device.login`) and revocations (`device.revoke` by an admin, `device.revoke_own` by
the device's owner) are in the audit log.

| Variable | Value |
|----------|-------|
| `TEMPA_TOKEN_SECRET` | HMAC key for access tokens, at least 32 bytes, from the secret store |
| `TEMPA_ENTRA_CLIENT_ID`, `TEMPA_ENTRA_CLIENT_SECRET` | confidential client for the verification page (add the redirect URI above to the `tempa-api` registration, and the groups claim to ID tokens) |

### Refresh grace window

Refresh tokens work once, and an old one coming back means a copy is in use. Two honest cases look the same:
two requests that refresh at the same moment (a browser tab that comes back after an hour sends several), and
an answer that never arrived (a hook that stopped waiting at its deadline, a dropped connection). So for
`TEMPA_REFRESH_GRACE_SECONDS` (20) after a rotation, the token **that rotation replaced** still gets a valid
answer; everything else is reuse as before.

| | Inside the window | After it, or a token of an earlier rotation |
|---|---|---|
| Web sign-in (`user_sessions.previous_refresh_jti`, `rotated_at`, migration `0061`) | the session's current refresh token again (the same `jti`), so both callers hold the same one | the session is revoked |
| CLI device (`refresh_tokens.used_at`) | a new token next to the one the rotation issued; the next rotation spends both | every refresh token of the device is dropped (`tempa login`) |

Theft is still found out: a copied token only works in the seconds after its owner used it, the thief and the
owner then hold tokens of the same generation, and whoever refreshes second after the window presents a spent
token, which ends the session or the device's login. Both flows lock the row they rotate (the session, the
device), so two simultaneous refreshes are one rotation and one grace answer, never two rotations; two polls of
an approved device code log in one device. tempa-web shares one refresh between simultaneous requests in a
process, and the CLI lets a refresh it stopped waiting for store its tokens before a hook exits (at most 1 s).

## Fleet: heartbeats and the device registry

The CLI sends `POST /v1/heartbeat` (device token) with `cli_version`, `harness`, `harness_version`, `os`,
`profile_version` and `cache_age_seconds`; tempa-api stores them on the device with `last_seen_at` and
answers `{latest_cli_version, update_available, stale_after_seconds, min_cli_version, cli_status}` (and the
`X-Tempa-Cli-Update` header) so the CLI can suggest an update ([cli-versions.md](cli-versions.md), TEMPA-114).
`TEMPA_LATEST_CLI_VERSION` sets the advertised version, `TEMPA_MIN_CLI_VERSION` the oldest supported one;
`TEMPA_DEVICE_STALE_AFTER_SECONDS` (default 3 days) when a device counts as stale.

Since TEMPA-132 the heartbeat also carries `account_kind` (the kind of Claude account of the last session:
`api_key`, `cloud`, `team_or_enterprise`, `personal` or `unknown`), `account_signal` (what the CLI based it
on, lowercase letters and underscores) and `training_attestation` (`{attested_at, cli_version}` from
`tempa attest --no-training`, or `null` once withdrawn); never which account ([accounts.md](accounts.md)).
A heartbeat without the fields (an older CLI) leaves the stored values alone.

`GET /v1/devices[?include_revoked=true]` lists the devices whose owner's default team lies in the caller's
`device.read` subtrees (`team_lead`, `node_admin`, `platform_owner`), each with its versions, last seen,
`stale`, `update_available`, `config` (`in_sync`, `behind` or `unknown`), `account_kind`, `account_signal`
and `training_attested_at`. `filter=stale` keeps the stale devices and `filter=behind` the ones behind on
the config (TEMPA-276); anything else is a 422.

### The overview per role (TEMPA-276)

`GET /v1/overview` counts what needs the caller's attention, each section only for the roles that act on it
and always in the caller's own scope:

| Section | Roles | What | Counted like |
| --- | --- | --- | --- |
| `team` | team lead, node admin, platform owner (`kpi.read`) | enrolment now; active developers this week (Monday to today, UTC); Tempa's deny rate in the last 7 days against the 7 before. `telemetry` is null without the telemetry store | the dashboard (`GET /v1/kpis/...`) on the same days |
| `devices` | team lead, node admin, platform owner (`device.read`) | stale devices and devices behind on the config; `can_revoke` with `device.revoke` | Fleet with `filter=stale` and `filter=behind` |
| `join_requests` | node admin, platform owner (`member.write`) | pending join requests the caller may decide | `GET /v1/join-requests` |
| `exception_requests` | team lead, node admin, platform owner (`config.approve`) | open exception requests the caller may decide (TEMPA-278) | `GET /v1/exception-requests` (its `open`) |
| `audit` | auditor, platform owner (`audit.read`) | entries of the last 7 days per action, and the chain check of their range | `GET /v1/audit?from=&to=` (its `total`) and `GET /v1/audit/verify` |
| `evidence` | auditor and platform owner of the whole tenant (`evidence.read` on the tenant node; never a device token) | the evidence report's readiness (TEMPA-288): `sections` (8), `unavailable` (section to reason: no live config, no telemetry store) and `last_report` (`at`, `by`, or null) | the report itself and its newest `evidence.report` audit entry (the evidence module's documentation) |

A section the caller's roles do not act on is null (an auditor reads KPIs, but gets no team section; a node
admin reads the audit log, but gets no audit section). A caller with no section at all, a developer for
example, gets a 403; so does a config token. Team is the lowest grain: no number names a developer. The MCP
tool is `get_overview`.

With `?node=<id>` (the team hub on the node's page) it counts only that node's subtree: `team`, `devices` and
`exception_requests`, each when the caller holds its permission on the node itself, so a node above the caller's
scope is never counted in part. The tenant-wide sections (`join_requests`, `audit`, `evidence`) are null, and
`node` echoes the node. An unknown node is a 404; a node where the caller's roles count nothing is a 403. The MCP
tool takes the same `node`.
