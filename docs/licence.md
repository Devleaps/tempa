# The licence file for enterprise modules (TEMPA-323)

Story: [TEMPA-323](backlog/stories/TEMPA-323-enterprise-licence-file.md). Enterprise modules ([modules.md](modules.md))
run only with a valid licence from Devleaps. The licence is checked **offline**, against public keys in the image:
an installation without internet works the same. The core (decide, guardrails, the profile, telemetry, every
core route) never looks at it. Community has no enterprise modules and needs no licence; the `cloud` module is
Devleaps' own service and needs none either.

## Installing a licence

Set one of these on tempa-api (setting both refuses to start):

| Variable | Value |
|---|---|
| `TEMPA_LICENCE_FILE` | a path to the licence file, for example a mounted secret `/etc/tempa/licence` |
| `TEMPA_LICENCE` | the licence itself (one line) |
| `TEMPA_LICENCE_CHECK_HOURS` | how often the licence is read again (default 24; 0: only at the start) |

The installers set one for you: the Helm chart's `licence.existingSecret` (a mounted Secret and
`TEMPA_LICENCE_FILE`), the Azure Container Apps module's `licence` variable (Key Vault and `TEMPA_LICENCE`), and on
one machine a `compose.override.yaml` that mounts `licence/` ([self-hosting.md](self-hosting.md#enterprise-modules-and-the-licence-file)).

tempa-api reads the licence at the start and then every day, so a renewed licence in the same file applies
without a restart. A module the licence did not allow at the start stays out until the next restart (its
routes, loops and MCP tools are not loaded). A licence that cannot be read or does not verify never stops tempa-api: its modules
stay inactive and the log says why (`module evidence 1.0.0 is not loaded: ...`).

Check a licence before you install it:

```sh
python -m tempa_api.licence verify /etc/tempa/licence
```

## What a module does under the licence

A module needs a licence when it sets `Module.licence_feature` (the name the licence must list) or has
`edition="enterprise"` (then it is listed under its own id).

| Licence | Module state | Effect |
|---|---|---|
| none, invalid (changed, wrong key, unknown key id), not listing the module, or before `not_before` | `inactive` | not loaded: no routes, loops, MCP tools, menu items or features. A licence that stops being valid at a daily read: every route of the module answers 403 |
| valid, up to `expires` | `active` | everything works |
| `expires` passed, within `grace_days` | `grace` | everything works; platform owners are told when it turns read-only |
| after `expires` + `grace_days` | `read_only` | reads (`GET`, `HEAD`, `OPTIONS`) work; every change answers **403** *"The evidence module is read-only: licence lic-0001 expired on … and its grace period ended on …"*; its loops stop (and do not start) |

### Tempa Cloud grants the enterprise modules

A module that sets `Module.grants_licences` (interface 1.4) licenses every other module, without a licence file:
the `cloud` module does, because on Tempa Cloud the plans and their entitlements decide what a tenant gets
(TEMPA-324). So the evidence module (`edition="enterprise"`, `licence_feature="evidence"`, [modules.md](modules.md#the-evidence-module))
runs when

- a valid licence lists `evidence` (an Enterprise installation), **or**
- the `cloud` module is active next to it (Tempa Cloud, and dev).

Without either it is not loaded: Community answers 404 on its routes and has none of its tools, menu items or
features. Next to the cloud module every module counts as `active`, and a licence file is not read for them.

Platform owners of the whole tenant see the licence on the overview (`GET /v1/overview`, `licence`): its state,
what it grants (licence id, customer, developers, the modules and their states) and a notice from **30 days
before** it expires, during the grace and once it is read-only. `licence` is null where nothing needs one.

Discovery (`/.well-known/tempa.json`) and `GET /v1/me` report the licence's `state` (`none`, `invalid`,
`not_yet_valid`, `valid`, `grace`, `expired`), `expires` and `grace_ends`, and each module's `licence` state.
They never carry the licence, its id or the customer.

## The format

A licence is a compact JWS (`header.payload.signature`, each part base64url without padding) signed with
Ed25519: the header is `{"alg": "EdDSA", "typ": "tempa-licence+jws", "kid": "<key id>"}`, the signature covers
the ASCII of `header.payload`, and the payload is

```json
{
  "licence_id": "lic-0001",
  "customer": "Example BV",
  "modules": ["evidence"],
  "developers": 50,
  "not_before": "2027-01-01T00:00:00Z",
  "expires": "2028-01-01T00:00:00Z",
  "grace_days": 30
}
```

`developers` is what the licence covers; it is shown to platform owners and not enforced. The public keys are
`tempa_api.licence.PUBLIC_KEYS`, a map from key id to the raw Ed25519 public key (base64url), so a key can
rotate: a new key gets a new id, and the old one stays while licences signed with it are still out.

Code: `api/tempa_api/licence/` (`__init__.py` pure parsing, verifying and states; `runtime.py` reading it and the
daily loop; `__main__.py` the command line), `loader.licensed` and `loader.licence_gate`. Tests:
`api/tests/test_licence.py`, `api/tests/test_licence_modules.py`.

## Issuing a licence (Devleaps)

The private key never leaves Devleaps and is never in a repository. Generate it once, offline, and put its
public half in `PUBLIC_KEYS` through a pull request:

```sh
openssl genpkey -algorithm ed25519 -out devleaps-licence-2027.pem
python -m tempa_api.licence public-key --key devleaps-licence-2027.pem
```

Issue a licence:

```sh
python -m tempa_api.licence issue --key devleaps-licence-2027.pem --key-id devleaps-2027 \
  --licence-id lic-0001 --customer "Example BV" --module evidence --developers 50 \
  --not-before 2027-01-01 --expires 2028-01-01 --grace-days 30 --out example.licence
```

The issuing command lives in the core for now; it moves to `tempa-enterprise` with the first enterprise module
(TEMPA-324). Until Devleaps adds its key to `PUBLIC_KEYS`, no licence verifies.
