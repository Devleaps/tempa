# Plans and entitlements (TEMPA-071)

Tempa's plans, their prices and what each includes live in **one catalogue**: a YAML file that tempa-api
validates when it starts, applies through one service function, and that tempa-web and the pricing page
(TEMPA-102) read. The catalogue is data: nothing in the code names a price or a limit.

> **Plans are a Tempa Cloud matter.** The open-source core has no plans and no limits; the catalogue ships with
> the closed cloud module, which holds the plans Devleaps sells and their prices. While its `status` is
> `proposal` the prices are indicative; setting `status: decided` (and raising `version`) makes them final.

## The catalogue

`modules/cloud/tempa_cloud/plans/catalogue.yaml` (or the file `TEMPA_PLAN_CATALOGUE` names):

| Key | What |
|-----|------|
| `version` | the catalogue's revision (raise it with every change; audit entries name it) |
| `status` | `proposal` or `decided` |
| `default_plan` | the plan of a tenant nobody put on a plan |
| `entitlements` | every entitlement once: `kind`, `name` and `unit` (customer language: the pricing page and the Plan card show them), `description`, for a `set` or `level` its `values`, `group` (the pricing page's comparison table groups its rows by it), `unlimited` (how a null limit reads; default "Unlimited") and `enforcement` (TEMPA-286, [below](#how-each-entitlement-is-enforced-tempa-286)) |
| `plans` | in display order: `name`, `description` (one line: who the plan is for), `public` (on the public catalogue and the pricing page), `recommended` (the one public plan the pricing page highlights), `highlights` (at most five short benefits on its pricing card), `price`, a value for every entitlement, and optionally `billing`: `stripe_prices` (TEMPA-073, the Stripe price per interval `month`/`year`, a lookup key or a price id), `payment_grace_days` (TEMPA-077, dunning), `trial_days` and `cancel_grace_days` (TEMPA-074), `partners_only` (TEMPA-170: sold to partner tenants only, never public) (the cloud module's billing documentation) |

Entitlement kinds: `limit` (a number, or null for unlimited; usage above it is over, at it is not), `flag`
(true or false), `set` (a list of the entitlement's values) and `level` (one of its values, lowest first).
Prices are EUR excluding VAT as decimal strings: `per_developer_month` (billed annually),
`per_developer_month_billed_monthly`, `minimum_developers`, `minimum_year` and `from` (a starting price); null
is by agreement.

**Validated at startup.** An unreadable file, YAML that does not parse, an unknown key, a plan without a value
for every entitlement, a value that does not fit its kind (a negative limit, an unknown set member, a level not
in its values), a negative price or a `default_plan` that is not a plan stops tempa-api (`Settings` refuses to
load, naming the file and the problem). `api/tests/test_plan_catalogue.py` covers each case.

## The entitlements

| Key | Kind | Usage (what the tenant uses now) |
|-----|------|-----------------------------------|
| `developers` | limit | this month's distinct active developers so far: the usage metering's billing figure ([metering.md](metering.md); 0 until metered) |
| `nodes` | limit | nodes in the tenant's tree, the tenant node included |
| `config_sources` | set (`managed`, `github`, `git`) | `managed` when Tempa is the source of truth (the UI and uploads), else the config source's kind |
| `harnesses` | set (the harness ids of [harnesses.md](harnesses.md)) | not measured |
| `telemetry_retention_days` | limit | the tenant's events retention as it applies (its setting, else `tenant.yaml`, else `TEMPA_TELEMETRY_RETENTION_EVENTS_DAYS`, capped by the plan, so never over) |
| `mcp_endpoints` | limit | MCP endpoints in the live config |
| `admin_mcp` | level (`read_only`, `full`) | not measured |
| `sso` | flag | whether an Entra directory routes its sign-ins into the tenant (operator-assigned) |
| `decision_trail` | flag | not measured: a hard flag (#678). The catalogue says which plans have it; a partner's clients have it through the Partner plan |

A key the catalogue adds without a measurement in `services/plans.py` is shown with its value and never over.

### How each entitlement is enforced (TEMPA-286)

Each entitlement's `enforcement` says how tempa-api holds a tenant to it. `GET /v1/plans`, the tenant's plan
status and MCP `list_plans` pass it on; the pricing page's comparison table and the Plan card write "Soft limit:
over it, admins get a notice and nothing stops." under a `soft` one and "Not applied yet." under a `not_applied`
one.

| Value | Means |
|-------|-------|
| `hard` | tempa-api refuses or applies it; `api/tests/test_plan_claims.py` names the function that does |
| `soft` | over it, the tenant's platform owners get a notice ([Soft limits](#soft-limits-tempa-075)); nothing is refused. Needs a measurement |
| `not_applied` | stated, not checked or applied yet; the story that applies it is named in the test. The default for a catalogue that does not say |
| `none` | not a limit: the same on every plan |

| Key | Enforcement | Where it is enforced | Over it |
|-----|-------------|----------------------|---------|
| `developers` | soft | `services/plans.notices`; in the hard mode also `refuse_over`, called by `POST /v1/nodes/{id}/invitations` (`routes/members.py`) | a notice; in the hard mode new invites get 409, domain join and sessions continue |
| `nodes` | soft | `services/plans.notices` | a notice |
| `config_sources` | none | nowhere: every plan has every source | n/a |
| `harnesses` | none | nowhere: every plan has every harness | n/a |
| `telemetry_retention_days` | hard | `services/plans.telemetry_retention`: the telemetry token carries at most the plan's days for events and aggregates, and the retention purge (`services/telemetry_retention.py`) deletes older rows (TEMPA-285); the home tenant is exempt | cannot be over: a longer `tenant.yaml` value is capped, a longer setting is refused with 422 (the home tenant: a notice) |
| `mcp_endpoints` | soft | `services/plans.notices`; the tempa MCP proxy serves every endpoint | a notice |
| `admin_mcp` | not_applied | nowhere yet: every plan gets every tool of the admin MCP server | nothing |
| `sso` | soft | `services/plans.notices` (an operator connects an Entra directory on any plan) | a notice |
| `decision_trail` | hard | `services/plans.decision_trail_allowed`: without it the profile carries the `decision_trail` setting as `false` with `needs_plan` (the CLI captures nothing) and every `/v1/decision-trails` endpoint answers 403 with the plan's message (#678, [telemetry.md](telemetry.md#decision-trail-678)); the home tenant is exempt | cannot be over: nothing is captured |

**Highlights are backed.** The cloud module's `tests/test_plan_claims.py` ties every highlight of a public plan
to an entitlement, a built feature, a plan it includes ("Everything in" another plan) or its Stripe price, refuses a highlight on an entitlement
that is not applied, and keeps words for what is not built (SCIM, SAML,
OIDC, private connectors, a service level agreement, several tenants, a dedicated environment) off the public
catalogue. The audit log, its export, delegated admins and approvals are on every plan, so no card sells them.
`entitlement(session, tenant, key, settings=...)` is the one place an entitlement is checked: the plan's value,
the usage and whether it is over.

**Soft.** Being over an entitlement refuses nothing by default: the API reports it (`over`, `notices`) and
tempa-web shows it ([Soft limits](#soft-limits-tempa-075)). A limit never breaks a developer's session (E6).

**Applied: telemetry retention** (TEMPA-285). The plan's `telemetry_retention_days` is the most days a tenant
keeps telemetry, events and aggregates alike: the telemetry token carries the shorter of the plan's value and
what the tenant's setting, `tenant.yaml` or the installation default says, and the retention purge deletes
older rows, rows written before a change included. A tenant may choose a shorter retention, never a longer
one: `PATCH /v1/tenant/settings` refuses that with 422 naming the plan's limit. A null limit (Enterprise,
"Custom") caps nothing. The installation's home tenant (`TEMPA_TENANT_ID`) is exempt: no plan caps it, and its
own setting, `tenant.yaml` or the installation default (90 and 396 days) decide, up to 3650 days; its usage
figure can therefore be over its plan's. Operators assign a plan to every customer tenant before it goes to
production, or it keeps the default plan's 14 days. See [telemetry.md](telemetry.md#retention).

## A tenant's plan

`tenants.plan` (migration 0033) holds a plan id; null (and an id the catalogue no longer has) is the default
plan. It is set by:

| Who | How |
|-----|-----|
| The installation's operators, any tenant | `PUT /v1/operator/tenants/{id}/plan` `{"plan": "team"}` (null: the default); tempa-web's operator console, MCP `set_tenant_plan` |
| A partner's `partner_admin`s, their own clients | `PUT /v1/partner/clients/{id}/plan`; tempa-web's client page, MCP `set_client_plan` |
| Billing, once Stripe is configured (TEMPA-073) | a paying subscription puts the tenant on its price's plan; an ended one takes back only the plan billing gave (the cloud module's billing documentation) |

An operator may assign any plan, also one that is not public (`partner`); an unknown plan is 400, a tenant that
is not there (or not the partner's client) 404, one being deleted 409. The same plan again changes nothing
(`changed: false`). Every change is audited as `tenant.plan_change` (from, to, the catalogue's version, by whom)
in the tenant and in the operators' home tenant or the partner tenant.

## Reading it

| Endpoint | Who | What |
|----------|-----|------|
| `GET /v1/plans` | anyone, no sign-in | the public catalogue: version, status, every entitlement's meaning, the public plans with prices and values; MCP `list_plans` (TEMPA-096) |
| `GET /v1/tenant/plan` | `platform_owner` of the tenant | the plan (`assigned`: false on the default), every entitlement with value, usage and `over`, the keys it is over, and `billing_portal_url` (tempa-web's Billing card once Stripe is configured and the tenant has a Stripe customer, else null; TEMPA-073, the cloud module's billing documentation); also `plan` in `GET /v1/tenant/settings`, and MCP `get_tenant_plan` (TEMPA-096) |
| `GET /v1/operator/tenants/{id}/plan` | operators | the same for any tenant (without `billing_portal_url`), plus `assignable_plans` (every plan of the catalogue in order, public or not, as `GET /v1/plans` shows a plan) and `default_plan` (what `null` means); the tenant list shows `plan: {id, name, assigned}`; MCP `get_tenant_plan` with `tenant` |
| `GET /v1/partner/clients/{id}/plan` | the partner's `partner_admin`s | the same for one of its clients (counts only); MCP `get_client_plan` |

A `PUT` answers what the `GET` does, with `changed`.

## Where it is in tempa-web (TEMPA-209)

The tenant's platform owners see the **Plan** card under the tenant settings on the Config page, read-only.

Operators assign a plan on the operator console's tenant page (`/operator/tenants/<id>`), and a partner's admins
on a client's page (`/partner/clients/<id>`, above the client's **Billing** card). Both show a **Plan** card:
the plan the tenant is on (assigned, or the default plan; marked when it is not public) and each entitlement
with the tenant's usage. **Change plan** opens a dialog:

1. A select of every plan of the catalogue, in its order, the ones that are not public marked, and *The default
   plan* (the `PUT` sends `{"plan": null}`); the plan it is on now is marked and cannot be chosen again.
2. A confirm step: who moves from which plan to which, the entitlements that change (now, after, the usage),
   and that this changes limits only: nothing is billed and no Stripe subscription changes (a tenant with a
   paying subscription goes back to its subscription's plan when billing next syncs).

tempa-api's message for a refused change (400 unknown plan, 404, 409 being deleted) shows in the dialog. The
API decides who may: when the `GET` is refused (403), the card says so and has no control. tempa-api does not
record who set a plan on the tenant (operator, partner or billing), so the card shows only whether it is
assigned; the audit log's `tenant.plan_change` entries say who (`by`).

## The pricing page (TEMPA-102)

The public `/pricing` and the home page are the cloud module's pages, not the core's ([web.md](web.md#the-public-home-page-tempa-101)):
Devleaps' own site, with its packages and prices. They read the public plans of `GET /v1/plans` for what the
catalogue sells, so they never disagree with what the API enforces. A build without the cloud module has
neither page, and no page links `/pricing`.

## Soft limits (TEMPA-075)

Over a limit, the people who can act on it are told; the people working are not stopped.

| Who | What they see |
|-----|---------------|
| The tenant's platform owners | `notices` in `GET /v1/tenant/plan` and in the tenant settings' `plan` (MCP `get_tenant_settings`): one message per entitlement it is over, for example "Developers: 9 active developers per month; the Free plan includes 5." tempa-web shows them as a banner on every page (only for platform owners of the whole tenant), linking to the Plan card |
| The tenant's developers | nothing, unless the tenant turns on the feature flag `plan.session_notice` (`PATCH /v1/tenant/settings` with `feature_flags`): then, while the tenant is over a limit, the profile carries one neutral line in `tenant.notice` and the SessionStart summary shows it under its first line: "Tempa: this organisation's plan is over one of its limits and its admins have been told; nothing changes for this session." No numbers, no plan, nothing to do |

**Never on a session's path.** `POST /v1/decide`, `GET /v1/profile`, the heartbeat, the telemetry token and
ingest, and the MCP proxy never look at a plan to decide anything. The session line is worked out in a
savepoint and left out when that fails, so a broken plan check never fails a profile
(`modules/cloud/tests/test_soft_limits.py` proves both, over every limit and in the hard mode).

**The hard mode** is a setting, off by default: `TEMPA_PLAN_ENFORCEMENT` is `soft` (notices only) or `hard`.
In `hard`, new invites (`POST /v1/nodes/{id}/invitations`, MCP `invite_member`) are refused with 409 while
the tenant is over its `developers` limit, with the notice as the reason; `enforcement` in the plan status
says which mode applies, and the banner says invites wait. Nothing else is refused in either mode: existing
people, roles, sessions, guardrails, sync and telemetry keep working. Turn it on only once the tiers are
decided (TEMPA-070) and billing can move a tenant to a bigger plan (TEMPA-073).
