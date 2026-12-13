# Spike TEMPA-068: the SAML and SCIM broker (Zitadel, Keycloak or WorkOS)

Story: [TEMPA-068](../backlog/stories/TEMPA-068-spike-sso-broker.md), epic TEMPA-E5. Written 2026-11-04 from
the vendors' own docs and pricing pages ([Sources](#sources)). Docs only: nothing is built, and **choosing the
broker is the product owner's decision** ([Decisions needed](#decisions-needed)). TEMPA-069 (the integration
itself) has not started.

## The question

Enterprise customers ask for two things Tempa does not have yet:

- **SAML single sign-on**: signing in through their own identity provider (Okta, Ping, ADFS, Entra ID over
  SAML, JumpCloud, OneLogin), configured per tenant, without Devleaps registering an app for each of them;
- **SCIM provisioning**: their directory creates, updates and removes Tempa users (and ideally groups), so a
  leaver loses access without anyone touching Tempa.

Tempa runs its own logins today ([auth.md](../auth.md)): Microsoft Entra (one directory, or any organisation
behind `TEMPA_ENTRA_MULTI_TENANT`), Google and GitHub (tempa-api runs the OAuth flow and issues its own user
tokens) and an e-mail link. Accounts, identities and users are Tempa's own (`services/accounts.py`): a provider
hands `sign_in` a `ProviderIdentity`, and Tempa decides the tenant, links accounts by verified e-mail and
applies the tenant's login policy (TEMPA-067). The epic decided "own OIDC first, a broker later": the broker
fits **behind** that model as one more provider and does not replace it.

| | The broker does | Tempa keeps |
|---|---|---|
| SAML service provider per tenant (metadata, certificates, attribute mapping) | yes | which tenant a connection belongs to |
| The customer's admin sets up the connection | ideally, self-service | who may open that self-service (platform owner or operator) |
| SCIM 2.0 endpoint for the customer's directory | yes | turning SCIM changes into users, members and roles, audited |
| Sessions, tokens, MFA rules | no | Tempa's user tokens, the login policy, the operators' MFA |
| Entra, Google, GitHub and e-mail logins | no | as today |

## Criteria

1. **EU residency.** Tempa's data stays in the EU (Scaleway `nl-ams`, ClickHouse in `fr-par`;
   [operations.md](../operations.md#data-protection-and-residency)). Identities, e-mail addresses and directory
   data pass through the broker, so it is a sub-processor (or runs in our cluster).
2. **Cost** at our scale: a handful of Enterprise tenants first, tens later.
3. **SCIM**: users and groups, inbound (the customer's directory pushes to us), per tenant.
4. **Operational load**: what Devleaps runs, patches and watches.
5. **Fit with Tempa's own logins**: Tempa talks to the broker as one more provider (OIDC or OAuth style); the
   broker is not the session store or the user store.

## The candidates

### Zitadel

- **What.** An identity platform (Go, Postgres) with organisations (one per tenant), identity providers linked
  per organisation or for the whole instance (SAML, OIDC, Entra ID templates, Google, GitHub), and a SCIM 2.0
  service provider. Cloud or self-hosted ([identity providers][zitadel-idp], [SCIM][zitadel-scim]).
- **EU residency.** Zitadel Cloud offers data residency in the EU, US, Switzerland and Australia
  ([pricing][zitadel-pricing]); self-hosted runs where we run it (our Kapsule cluster and Postgres).
- **Cost.** Cloud Free: 100 daily active users, 3 identity providers. Pro: US$100 a month, 25,000 daily active
  users, still **3 identity providers**. Enterprise: custom ([pricing][zitadel-pricing]). With one SAML
  connection per Enterprise tenant we pass 3 quickly, so Cloud means the custom Enterprise plan. Self-hosted is
  free under AGPL-3.0 since v3 (2025): running it unmodified creates no obligations, and a commercial licence
  exists ([AGPL move][zitadel-agpl]).
- **SCIM.** **Users only**: *"Group provisioning and other extended schemas are not supported"*
  ([SCIM][zitadel-scim]); one endpoint per organisation, `/scim/v2/{orgId}` ([Okta guide][zitadel-scim-okta]).
  Without groups, roles cannot follow the customer's directory groups.
- **Operational load.** Cloud: low, one more sub-processor (a Swiss company, EU region). Self-hosted: one Go
  service on our Postgres, its upgrades, and its admin console to secure.
- **Fit.** Good: Tempa is one OIDC client of Zitadel, and each Tempa tenant maps to one Zitadel organisation
  with its SAML provider. Zitadel would also happily be the login for Google, GitHub and Entra; we would not use
  that part.

### Keycloak

- **What.** The CNCF open-source identity server (Java, Postgres), Apache 2.0. Identity brokering to external
  SAML and OIDC providers, realms, and **Organizations**, fully supported since 26.0; since 26.8 an identity
  provider can be linked to several organisations ([admin guide][kc-admin], [26.0][kc-26],
  [26.8 release notes][kc-268]).
- **EU residency.** Self-hosted (or a third party's managed Keycloak): wherever we run it.
- **Cost.** No licence fee. The cost is people: running, upgrading and securing a Java identity server.
- **SCIM.** A native SCIM API arrived as a preview in 26.7 and is **supported since 26.8**: *"the SCIM API is
  promoted from preview to supported"* ([26.8 release notes][kc-268]). Keycloak is the SCIM service provider
  (inbound), with users and groups. It is weeks old: expect rough edges.
- **Operational load.** The highest of the three: a JVM service with a large configuration surface (realms,
  flows, themes), frequent releases and CVEs to follow, and an admin console that is itself an attack surface.
  There is no customer-facing setup portal: we would build the per-tenant SAML setup ourselves.
- **Fit.** Good technically (Tempa is one OIDC client; one organisation per tenant), but heavy for the part of
  it we would use.

### WorkOS

- **What.** A developer API for enterprise features: SSO (SAML or OIDC to any identity provider), Directory
  Sync (SCIM and directory APIs) and a hosted **Admin Portal** where the customer's IT admin sets up the
  connection. The SSO API is OAuth 2.0 style (`getAuthorizationUrl`, then `getProfileAndToken`) and works "as
  middleware", without managing the app's user database ([SSO][workos-sso]): it sits next to an existing login.
  Directory changes arrive by webhooks or the Events API ([Directory Sync][workos-ds]).
- **EU residency.** **Not stated** on the pricing or security pages ([pricing][workos-pricing],
  [security][workos-security]): SOC 2 Type 2, GDPR and CCPA compliant, but no EU region offered publicly. A US
  sub-processor holding Enterprise customers' identities and directories is the main risk with EU buyers.
- **Cost.** Per connection: SSO US$125 each for 1 to 15 connections, down to US$65 for 51 to 100; Directory
  Sync the same tiers ([pricing][workos-pricing]). The page does not state the billing period (to confirm with
  WorkOS). AuthKit (their user management) is free up to 1M monthly active users, but we would not use it. Ten
  Enterprise tenants with SSO and SCIM: about US$2,500 per period.
- **SCIM.** Yes: users and groups from many directories (Okta, Google Workspace, Workday, Active Directory
  and more), normalised ([Directory Sync][workos-ds]).
- **Operational load.** The lowest: nothing to run; a sub-processor, a webhook endpoint and an API key in the
  vault.
- **Fit.** The closest to Tempa's model: Tempa keeps its sessions and users and calls WorkOS the way it calls
  Google, and the Admin Portal saves us building the SAML setup UI.

## Comparison

| | Zitadel | Keycloak | WorkOS |
|---|---|---|---|
| EU residency | Cloud: EU region; or self-hosted | self-hosted | **not stated** (open question) |
| Cost at 10 Enterprise tenants | Cloud: custom Enterprise plan; self-hosted: free (AGPL) plus our time | free plus our time | about US$2,500 per period (SSO and SCIM) |
| SAML SSO per tenant | yes, a provider per organisation | yes, a provider per organisation | yes, a connection per organisation |
| SCIM users | yes | yes (since 26.8) | yes |
| SCIM groups | **no** | yes (new) | yes |
| Customer self-service setup | the organisation's console (to expose or wrap) | none (we build it) | **hosted Admin Portal** |
| What we run | Cloud: nothing; self-hosted: a Go service | a Java service, the most configuration | nothing |
| Fit as one more provider | OIDC client | OIDC client | OAuth-style API, made for it |
| Licence | AGPL-3.0 (or commercial) | Apache 2.0 | proprietary SaaS |

## Recommendation

**Self-hosted Zitadel in our own cluster, unless WorkOS confirms EU data residency in writing.**

- EU residency decides it for our buyers (Dutch and European enterprises). Zitadel is the only candidate with
  both a managed EU option and a self-hosted one on our own Postgres, with a setup console per organisation.
- Its gap is **SCIM groups**. For TEMPA-069 that means SCIM creates, updates and deactivates users, and roles
  keep coming from Tempa (or from Entra groups for Entra tenants). If customers need directory groups to drive
  roles from day one, revisit: Keycloak 26.8 has them, and so does WorkOS.
- Keycloak brings the most features without a licence fee, but the highest operational load and a SCIM API
  that is weeks old. It is the fallback if AGPL is unacceptable.
- **If WorkOS can store and process data in the EU**, it is the better product fit: nothing to run, groups, and
  the Admin Portal; its price per connection is easy to pass on in the Enterprise plan.

Whatever the broker, TEMPA-069 keeps Tempa's model: the broker is one more `ProviderIdentity` source
(`provider: "saml"`, the broker's stable subject), a SAML connection belongs to exactly one tenant (assigned
like an Entra directory), SCIM writes go through the same services as invites and member changes and are
audited, and a tenant's login policy can require SAML.

## Decisions needed

1. **Which broker**: Zitadel (recommended, self-hosted), Keycloak or WorkOS.
2. **Hosted or self-hosted** (for Zitadel): Zitadel Cloud in the EU (custom Enterprise price beyond 3
   identity providers, one more sub-processor) or self-hosted in our Kapsule cluster (AGPL, our operations).
3. **SCIM groups**: are users enough for the first Enterprise customers (roles from Tempa), or must directory
   groups map to roles from day one (rules Zitadel out today)?
4. **Ask WorkOS** whether data can be stored and processed in the EU, and the billing period of their prices
   per connection. A yes reopens the choice.
5. **Who sets up a connection**: the tenant's platform owner (self-service in tempa-web) or Devleaps'
   operators (as for Entra directories today).
6. **Which plans** get SAML and SCIM: Enterprise only, or Business too (it changes the cost per tenant).

## Open questions

- Does a first customer need IdP-initiated SAML (a tile in Okta), or is SP-initiated sign-in enough?
- Must a SCIM deactivation revoke the person's CLI devices at once (Tempa can revoke devices), or at the next
  refresh?
- Does a dedicated installation (TEMPA-059) get its own broker, or share one? A shared broker would hold a
  dedicated customer's identities outside its installation.

## Sources

Read on 2026-11-04 (the Okta guide and the AGPL post through a web search of the vendor's site; the rest
fetched directly). Prices and features change: check them again before signing anything.

- Zitadel: [pricing][zitadel-pricing], [identity providers][zitadel-idp], [SCIM v2.0][zitadel-scim],
  [SCIM with Okta][zitadel-scim-okta], [the move to AGPL-3.0][zitadel-agpl]
- Keycloak: [server administration guide][kc-admin], [26.0.0 released][kc-26], [26.8 release notes][kc-268]
- WorkOS: [pricing][workos-pricing], [SSO][workos-sso], [Directory Sync][workos-ds], [security][workos-security]

[zitadel-pricing]: https://zitadel.com/pricing
[zitadel-idp]: https://zitadel.com/docs/guides/integrate/identity-providers/introduction
[zitadel-scim]: https://zitadel.com/docs/guides/manage/user/scim2
[zitadel-scim-okta]: https://zitadel.com/docs/guides/integrate/scim-okta-guide
[zitadel-agpl]: https://zitadel.com/blog/apache-to-agpl
[kc-admin]: https://www.keycloak.org/docs/latest/server_admin/index.html
[kc-26]: https://www.keycloak.org/2024/10/keycloak-2600-released
[kc-268]: https://www.keycloak.org/docs/26.8.1/release_notes/
[workos-pricing]: https://workos.com/pricing
[workos-sso]: https://workos.com/docs/sso
[workos-ds]: https://workos.com/docs/directory-sync
[workos-security]: https://workos.com/security
