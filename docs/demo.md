# Demo mode (non-production only)

A demo or a live test of an installation needs developers at work: devices that log in, sessions that ask for
profiles and decisions, telemetry that fills the work board, fleet, guardrails and dashboard. Demo mode
(TEMPA-040) lets a script do that with **fictional users**, without a real sign-in. It is for a staging or test
installation only; tempa-api refuses it on a production host.

What this repository provides is the demo mode of tempa-api: the settings, the routes and the safeguards below.
The orchestrator that plays developers against an installation (seeding demo repositories, replaying scripted
sessions through the real `tempa` CLI, resetting afterwards) is not part of this repository: Devleaps keeps its
own for Tempa Cloud. Anything that calls the routes below with the demo key can play that role.

## What it does

With demo mode on, a caller holding the demo key can get device tokens for the configured fictional users, the
same tokens `tempa login` gets, and revoke them all again. Everything after that is the ordinary API: the
`tempa` CLI and the plugin's hooks run with those tokens exactly as for a person, so profiles, `/v1/decide`,
work items, steps and telemetry are real.

- Each user becomes `<id>@demo.tempa.invalid` (subject `demo:<id>`), developer on their team only, in the
  home tenant (`TEMPA_TENANT_ID`, see [auth.md](auth.md#tenants-which-tenant-a-request-works-in)). The team
  must be in the home tenant's live config, for example from an overlay config repository with the demo teams
  (`TEMPA_CONFIG_OVERLAY_REPO`, [config.md](config.md)).
- Demo users have role source `demo` ([auth.md](auth.md)); their `.invalid` addresses never receive mail.
- Demo devices are marked `demo: true` in the fleet API and get a "demo" badge in tempa-web. Every demo login
  and revoke is in the audit log with channel `demo`.

## Configuring it

| Variable | What |
|----------|------|
| `TEMPA_DEMO_USERS` | JSON list of fictional users; empty (the default) turns demo mode off |
| `TEMPA_DEMO_KEY` | the bearer token callers of `/v1/demo` present; a secret, from the environment's secret store |
| `TEMPA_PRODUCTION_HOSTS` | hosts on which demo mode refuses to start; put your production host in it (for example `["tempa.example.com"]`) |

```json
[{ "id": "anna", "name": "Anna (demo)", "team": "demo-dev" }, { "id": "chen", "name": "Chen (demo)", "team": "demo-web" }]
```

A user's `id` is a short lowercase name (`^[a-z][a-z0-9-]{0,31}$`), `name` is what tempa-web shows and `team` the
node id of a team in the home tenant's live config. All settings: [configuration.md](configuration.md).

## The routes

| Route                                                           | What                                                          |
| --------------------------------------------------------------- | ------------------------------------------------------------- |
| `POST /v1/demo/devices` `{"user": "anna", "device_name", "os"}` | A new device for that user; the same tokens `tempa login` gets |
| `POST /v1/demo/revoke`                                          | Revoke every demo device (a reset); real devices never        |

Both answer **404 without demo mode**, 503 without a key, 401 with a wrong one; an unknown user is 422 and a
team that is not in the live config 409. Code: `api/tempa_api/routes/demo.py` and `api/tempa_api/services/demo.py`.

Revoking the demo devices does not delete what the sessions did: their work items, audit entries and telemetry
stay under the demo teams, as history of the runs.

## Why never in production

Demo users skip the identity provider: anyone with the demo key can act as them. That is acceptable on a
staging or test installation, where they only exist in fictional teams and repositories, and never in
production. So set the variables only in the non-production environment's deployment, and keep your production
host in `TEMPA_PRODUCTION_HOSTS`: tempa-api **refuses to start** with `TEMPA_DEMO_USERS` set when
`TEMPA_PUBLIC_URL` is one of those hosts.
