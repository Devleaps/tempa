# Modules

tempa-api is an open core (TEMPA-318, epic #697): enterprise modules (such as Evidence) and the cloud-only code
(tenants, partners, billing) plug into the core as **modules**. A module adds routes, background loops, MCP tools,
settings, tables, console menu items and console pages without a change in the core. Without modules, tempa-api
runs exactly as it does with none installed: everything below is opt-in.

## Where the modules live

Devleaps' modules are folders of this repository, `modules/<id>/`, each a package of its own (TEMPA-324). The
public core is published without that folder (`scripts/public-exclude.txt`, TEMPA-327), so the core must build,
start and pass its tests without it:

```text
modules/<id>/
  pyproject.toml          # hatchling; the entry point in `tempa.modules`; dependencies are tempa-api's
  tempa_<id>/             # the Python package: MODULE, routes, MCP tools, settings
  tempa_<id>/migrations/  # its own Alembic chain (if it has tables)
  tests/                  # pytest, with the core's fixtures (api/tests/plugin.py)
  web/app/**              # console pages and Next.js API routes, laid over tempa-web (Console pages)
  web/public-app/**       # public pages outside the signed-in console (Console pages)
  docs/                   # internal docs; never in an image or the public snapshot
```

- **The core never imports a module.** `api/` imports only `tempa_api`, `tempa_config` and its own helpers
  (`api/tests/test_module_boundary.py` fails otherwise); a module reaches the core through its entry point, and
  the core reaches a module only through the interfaces below. In tempa-web the same holds: core pages never
  import from `(modules)`; a module's pages import the console's components (`@/components/...`, `@/lib/...`).
- **Development and tests run with every module.** `api/pyproject.toml` installs each one editable in the dev
  group (`[dependency-groups]`, `[tool.uv.sources]`); the snapshot drops those lines. `uv run pytest` in `api/`
  runs `../modules/*/tests` too, `ruff` and `mypy` cover `../modules` in CI (`api-lint`), and tempa-web's `pnpm
  lint`, `typecheck` and `test` lay the modules' pages over the console first, so their tests run with the core's.
- **Images pick their modules** with the build argument `TEMPA_MODULES` (ids separated by spaces or commas) in
  `api/Dockerfile` and `web/Dockerfile`. `all`, the default, takes every module in the checkout: the release
  images, and so dev, have all of them, and the public core (no `modules/`) builds as Community. An empty value
  builds Community from this repository; a named module that is not there stops the build.
  `docker build -f api/Dockerfile --build-arg TEMPA_MODULES="evidence" .` is an Enterprise image. The Community,
  Enterprise and Cloud images are all built this way (TEMPA-326, [releases.md](releases.md#images)).
- **A module's own repository builds on a pinned core** (TEMPA-348, [releases.md](releases.md#repositories)). Devleaps'
  modules are also kept in repositories of their own, one per product, each with the module at its root. Such a
  repository names the core release it is built on in `core.version` (a `vX.Y.Z` tag of the core), checks the core
  out at that tag, copies itself into the core's `modules/<id>/`, and then runs the module's tests with the core's
  fixtures and builds the images with the core's Dockerfiles, exactly as above. The core needs no change for it, and
  moving a module to a newer core is one pull request that changes `core.version`.

The interface is `tempa_api.modules` (the types) and `tempa_api.modules.loader` (finding and loading).

## Finding modules

A module is a Python distribution installed next to tempa-api (the images install the modules `TEMPA_MODULES`
names). It declares an entry point in the group `tempa.modules`:

```toml
# pyproject.toml of the module's distribution
[project.entry-points."tempa.modules"]
evidence = "tempa_evidence:MODULE"
```

The entry point names a `Module`, or a function without arguments that returns one. Code that has no
distribution of its own (the test suite) calls `tempa_api.modules.loader.register(module)`, or uses the
`registered(...)` context manager; the loader finds both the same way.

Modules load in the order of their ids, so routes, loops, MCP tools and menu items always come in the same
order. They are found when the app is created (`create_app`), before it serves anything.

## Declaring a module

```python
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from tempa_api.modules import API_VERSION, MenuItem, Module


class EvidenceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TEMPA_EVIDENCE_", extra="ignore")
    report_cache_minutes: int = 10


MODULE = Module(
    id="evidence",
    version="1.2.0",
    api_version=API_VERSION,  # the interface this module was built for
    routers=(router,),
    loops=(refresh_loop,),
    mcp_tools=register_tools,
    settings=EvidenceSettings,
    migrations=Path(__file__).parent / "migrations",
    menu=(MenuItem(section="evidence", label="Evidence+", href="/evidence-plus", icon="evidence",
                   roles=("platform_owner", "auditor"), feature="evidence"),),
)
```

| Field         | What it registers                                                                                     |
| ------------- | ----------------------------------------------------------------------------------------------------- |
| `id`          | Lowercase letters, digits and `_`, starting with a letter, at most 40 characters; unique              |
| `version`     | The module's own version (reported in discovery, TEMPA-320)                                           |
| `api_version` | The module interface it was built for: `tempa_api.modules.API_VERSION` at build time                  |
| `routers`     | FastAPI routers, included after every core route, so a module never replaces a core path              |
| `loops`       | Background loops, started in the app's lifespan after the core's, cancelled when it ends              |
| `mcp_tools`   | A function that adds tools to the Tempa MCP server                                                    |
| `settings`    | A pydantic-settings class, loaded at the start                                                        |
| `migrations`  | A folder of Alembic revisions, in the module's own version table                                      |
| `menu`        | Console menu items, shown by tempa-web for whoever may see them ([Menu items](#menu-items))           |
| `edition`, `features` | What the module makes the installation and the features it adds (interface 1.2)               |
| `licence_feature` | What the licence file must list for the module to run (interface 1.3, [licence.md](licence.md)) |
| `overview`    | The module's section of `GET /v1/overview`, under its id (interface 1.4, [Overview sections](#overview-sections)) |
| `grants_licences` | This module licenses every other one without a licence file (interface 1.4: the cloud module) |
| `mcp_urls`    | MCP endpoint urls it adds to the environment's (interface 1.5, [MCP urls](#mcp-urls-of-the-environment-interface-15)) |
| `check`       | Checks its settings against the core's at the start (interface 1.6, [Checking settings](#checking-settings-against-the-cores-interface-16)) |
| `extras`      | `TenantExtras`: what the core's views of tenants show of plans, billing and partners (interface 1.6, [Core interfaces](#core-interfaces-interface-11)) |

### Routes

Plain FastAPI routers, with the core's dependencies: `PrincipalDep` and the permission checks of
`tempa_api.auth.deps`, `SettingsDep`, the database session. Authorize every route against the caller, as the
core does. A module's own settings come through a dependency:

```python
from tempa_api.modules.loader import settings_dependency

EvidenceSettingsDep = Annotated[BaseSettings, Depends(settings_dependency("evidence"))]
```

### Background loops

A loop is `async def loop(settings: Settings, module_settings: BaseSettings | None) -> None`: it gets the core's
settings and the module's own (None without a settings class), and runs until the lifespan cancels it. A loop
that a setting turns off returns at once. Every replica runs it, like the core's loops: make it idempotent or
take an advisory lock.

### MCP tools

`mcp_tools` gets a `tempa_api.mcp_server.McpTools`: the `server`, and the helpers the core tools use. A tool
calls the module's REST route in-process with the caller's own token, so it can never do more than the caller
could in the browser, and audit entries record the channel `mcp`:

```python
from tempa_api.mcp_server import READ, McpTools


def register_tools(tools: McpTools) -> None:
    @tools.server.tool(annotations=READ)
    async def get_evidence_report(ctx: Context, start: str | None = None) -> Any:
        """..."""
        return await tools.call(ctx, "GET", "/v1/tenant/evidence-report", params=tools.params(start=start))
```

`tools.seg(value)` keeps a tool argument one path segment. A tool name the core or an earlier module has taken
stops the start. Only active modules add tools, so the MCP server lists only what the installation runs.

### Settings

A pydantic-settings class whose `env_prefix` starts with `TEMPA_` (by convention `TEMPA_<MODULE>_`). It is
loaded when the app is created: an invalid or missing required value stops the start, with the field and the
problem in the message but never the value (it may be a secret). A variable the core or another module reads
already is refused. Like the core's settings, the module's leave the process environment while the app serves
(threat model T-POL-6, `tempa_api/environment.py`), so read them from the loaded object, never from
`os.environ`.

### Migrations

A module's revisions live in its own folder and run in its **own version table**, `alembic_version_<id>`. The
core's chain and its `alembic_version` stay as they are:

- `alembic upgrade head` (the `migrate` init container) and `alembic upgrade heads` first bring the core to its
  head, then every active module's revisions to their heads, in the order of the ids, in one transaction under
  the migration lock. Every upgrade then grants the app role again, so a module's new table is reachable at once.
- Other commands (an upgrade to one core revision, `downgrade`, `stamp`, `current`, `check`) touch the core
  only. A module's downgrade is the module's own tooling.
- The core's version table never names a module revision, so taking a module out (Enterprise back to Community)
  leaves the core's upgrades working; the module's tables and version table stay until someone drops them.
- Give the first revision `down_revision = None` and `branch_labels = ("<id>",)`; revision ids start with the
  module's id (`evidence_0001`) so they never collide with the core's numbers. Follow the core's migration
  rules: idempotent, re-runnable, never edit a revision that has shipped.

`alembic check` compares the core's models only: it leaves out every `alembic_version_<id>` table and, for a
module with migrations, the tables whose names start with its id and `_` (the cloud module's
`cloud_installations`, TEMPA-346), so name a module's tables that way.

### Menu items

`MenuItem(section, label, href, icon, roles, feature)` (TEMPA-319). The console shows an item when all of these
hold:

- the module runs (loaded, and its licence lets it: [licence.md](licence.md));
- the licence turns `feature` on: the feature is among the running modules' features (None: always);
- the person holds one of `roles` (empty: anyone signed in).

`GET /v1/me` hands tempa-web exactly the items the caller sees (`menu`, built by
`ActiveModules.menu_json`): `{module, section, label, href, icon, read_only}`, where `read_only` means the
module's licence ended. tempa-web builds its side menu from one registry, the core's items (`web/src/lib/nav.ts`)
plus these.

- `section` is a group of the side menu: `organisation`, `agents`, `insights`, `evidence`, `admin` or `me`.
  Any other section goes under a **Modules** heading.
- `icon` is one of the menu's icons (`NAV_ICONS` in `web/src/lib/nav.ts`, such as `evidence`, `dashboard` or
  `settings`); any other gets the generic module icon.

### Console pages

A module brings its tempa-web pages and Next.js API routes as App Router files under `modules/<id>/web/app/`, the
way the plugin build lays `plugins/overlays/<harness>/` over `plugins/core/`. `web/scripts/modules.mjs` runs first
in `pnpm dev`, `build`, `lint`, `typecheck`, `test` and so in `web/Dockerfile`. It copies them into
`web/src/app/(app)/(modules)/`, inside the signed-in console: `modules/evidence/web/app/evidence/page.tsx` is
served at `/evidence`, `modules/evidence/web/app/api/evidence/dpia-starter/route.ts` at
`/api/evidence/dpia-starter`. `TEMPA_MODULES` picks the modules as in the images (unset: all);
`TEMPA_WEB_MODULES` names more folders that hold `<id>/web/app` or `<id>/app` (separated by `:`), for a module
checked out elsewhere. The generated folder is never committed. A page or route the core has, or that two modules
bring, stops the build. Without modules the build is the Community console.

Public pages, outside the signed-in console, come as `modules/<id>/web/public-app/` (or `<id>/public-app` in a
`TEMPA_WEB_MODULES` folder): the overlay copies them into `web/src/app/(public-modules)/`, next to the core's public
pages, so `modules/cloud/web/public-app/pricing/page.tsx` is served at `/pricing`. The same rules hold: the folder is
generated and never committed, `TEMPA_MODULES` picks the modules, and a path the core has (signed in or public),
or that two modules bring in either folder, stops the build. The core never imports from `(modules)` or
`(public-modules)` (ESLint `no-restricted-imports` in `eslint.config.mjs`).

The overlay also writes `web/src/generated/module-pages.ts` (generated, never committed): `MODULE_PUBLIC_PAGES`,
the URL paths of the public pages the modules brought (route groups and private folders left out), empty without
modules. That is how the core links to a module's public page only when the build has it: these paths need no
sign-in (`isPublicPath`) and are in the sitemap; a module's `home` page is the public home page at `/` for a
visitor without a sign-in (without one, `/` is the console and a visitor goes to `/login`), and a module's
`pricing` page turns on the Pricing link (`PRICING_PUBLIC`).

A module's page imports the console's components (`@/components/...`, `@/lib/...`) and its own files by relative
paths (private folders such as `evidence/_lib/`, which are no routes). It reads through the API like every core
page: the typed client's `moduleGet(path, query)` and `moduleRaw(path)` call a module's own `GET /v1/...` routes
server-side with the viewer's token (the core's registry `API_CALLS` lists only the core's calls). It still checks
the viewer itself: the menu only hides the link. Its tests (`*.test.ts(x)`) run with tempa-web's; a test that
imports from `web/test/` counts the `../` from where the overlay copies it. Files that several of a module's pages
share go in a private folder of the module's own (the cloud module's `_cloud/`).

### Slots in the core's pages

A module that adds to a page the core owns (a card on the operator's tenant page, a tab in the operator console)
brings one file, `modules/<id>/web/app/_slots/<id>.tsx` (or `.ts`), that exports `slots: ModuleSlots`
(`web/src/lib/module-slots.ts`). The overlay copies it like any page file and writes
`web/src/generated/module-slots.ts` (generated, never committed): `MODULE_SLOTS`, every module's `slots` in the
order of the module ids, empty without modules. Any other file under a module's `_slots/` stops the build. The
core reads the slots on the server only; every slot is optional:

| Slot | Where | What |
| ---- | ----- | ---- |
| `operatorTenants` | the operator console's Tenants page (`/operator`), below the list | a component, given the viewer (`me`), inside the page's query provider |
| `operatorTenant` | an operator's tenant page (`/operator/tenants/<id>`), below the operator settings | a component, given `me` and the tenant; it may update the tenant's cached detail (`["operator", "tenant", id]`) |
| `people` | the People page (`/people`), above the node's people | a component, given `me` |
| `operatorLinks` | the operator console's tabs, after the core's | `{ href, label, feature? }` |
| `settingsLinks` | the Settings tabs, first; the first one is the Settings landing page and takes the place of the core's "Limits and retention" tab, which stays at `/settings/limits` | `{ href, label, feature? }` |
| `publicAction` | the call to action of the core's public pages | an async function: `{ href, label, external }`, or null for the core's "Apply for access"; a failure counts as null |
| `loginErrorPages` | the sign-in callback | the sign-in refusals tempa-api returns that a page of the module explains, by reason; the callback sends them there with `?error=<reason>` instead of to `/login` |
| `signupPage` | the sign-in start (`/api/auth/provider`) | the public page whose form starts a sign-in to create an organisation (`signup=1`); a start that cannot be made goes back there with `?error=not_configured` instead of to `/login` |
| `trustPages` | the public footer, and the "See also" of the core's What Tempa collects page | `{ href, label }` of the module's own public trust pages, after the core's (`trustPages()`); the cloud module's sub-processors and legal pages |
| `whyPages` | the positioning pages: `/why/<slug>`, the hub at `/why`, every page's "Read on" and the sitemap | whole positioning pages (`WhyPage` from `@/lib/positioning`) of the module, after the core's; a slug the core already has is left out (`whyPages()`) |

A link (`operatorLinks`, `settingsLinks`) with a `feature` shows only where the installation has it
(`hasFeature`); a component checks the viewer itself, like a module's page. A slot file imports what it renders
from its own module (`_cloud/` and the like) and only the core's stable files (`@/lib/api-types`, `@/lib/nav`,
`@/components/...`); its components never import `@/lib/module-slots`, so they run on a core without slots too.

### Overview sections

`overview(context)` (interface 1.4) adds the module's part of the tenant-wide overview, `GET /v1/overview`, under
the module's id. It gets an `OverviewContext` (the request's session bound to the caller's tenant, the core
settings, the caller and whether a telemetry store is configured) and returns a JSON object, or None when the
caller may not see it: it checks the caller itself, like a route. A key the core has already stays the core's.
The evidence module adds `evidence`, its readiness (TEMPA-288).

## The evidence module

`modules/evidence` (TEMPA-324), package `tempa_evidence`, id `evidence`, `edition="enterprise"`,
`licence_feature="evidence"`, features `evidence_report` and `dpia_starter`:

- routes `GET /v1/tenant/evidence-report` and `GET /v1/tenant/dpia-starter` (`evidence.read` on the tenant node;
  audited), the MCP tools `get_evidence_report` and `get_dpia_starter`, the overview's `evidence` readiness;
- the console's Evidence report page (`/evidence`) and the DPIA starter download (`/api/evidence/dpia-starter`),
  and its menu item under Evidence for platform owners and auditors.

It runs with a licence that lists `evidence`, or next to the `cloud` module, whose plans grant the enterprise
modules ([licence.md](licence.md#tempa-cloud-grants-the-enterprise-modules)). Without it the core keeps the audit
log, the Privacy page (`GET /v1/tenant/privacy`, `get_privacy`) and the decision trails; the report's routes
answer 404, and the console has no report, no menu item and lands an auditor on the Overview.

### Core interfaces (interface 1.1)

Community is the whole product without plans or limits, on one tenant, without billing (TEMPA-321). The core
never asks the plan catalogue, the operators' tenant lifecycle or Stripe directly: it asks three interfaces of
`tempa_api.providers`, and a module may provide each instead of the Community default.

| Field          | Interface         | Community default                                                    | What the core asks                                                                                                     |
| -------------- | ----------------- | -------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `entitlements` | `Entitlements`    | everything allowed, no limits, no plan                               | the retention cap, the decision trail, a limit before an invite (409), the session notice, the tenant's plan          |
| `tenants`      | `TenantLifecycle` | one tenant: creating, suspending and deleting tenants answer 404; no signup | whether an action is on this installation (`refusal`), whether signup is open, and (1.6) the signup form after a sign-in that came to sign up (`offer_signup`) |
| `billing`      | `BillingHooks`    | nothing                                                              | the background loops billing needs, started in the lifespan                                                            |
| `extras` (1.6) | `TenantExtras`    | nothing                                                              | what the operators' tenant list and detail show of plans, billing and partners' directory requests; the plan of the first-run checklist (`plan_ref`); the partner's audit entry when a client revokes a partner role |

At most one active module provides each; two stop the start. `create_app` installs what applies and the core
reads it with `tempa_api.providers.active()`.

A module that provides `tenants` provides the **multi-tenant lifecycle** (TEMPA-322): with it, an installation
that leaves `TEMPA_MODE` unset serves many tenants; without one it serves its home tenant only, and
`TEMPA_MODE=multi` refuses to start ([operations/dedicated.md](operations/dedicated.md)).

Tempa Cloud is the `cloud` module, `modules/cloud` (package `tempa_cloud`, TEMPA-325). It provides these
interfaces (the plan catalogue, many tenants created by operators, partners and signup, a dedicated
installation pinned to one, the Stripe loops), so dev and prd run as before, and brings everything only Tempa
Cloud runs, with its routes, MCP tools and tests: the plan catalogue and each tenant's plan, Stripe billing and
dunning, partners and their clients (with their branding and packs), self-serve signup, the funnel, the cost per
tenant, creating tenants and partner relationships for the operators, the fleet of reporting installations
with its own migration chain, and contact requests from the public site. Its settings
(`tempa_cloud/settings.py`) keep their variable names (`TEMPA_STRIPE_*`, `TEMPA_SIGNUP_*`,
`TEMPA_PLAN_CATALOGUE`, `TEMPA_DEFAULT_TENANT_PACKS`, `TEMPA_FUNNEL_TOKEN`, the cost model, the deprecated
`TEMPA_SECOND_BRAIN_MCP_URL`, the contact link); the core no longer reads them, so they are not in
[configuration.md](configuration.md). The tables stay in the core's migration history; `tenants.kind`,
`partner_id`, `billed_to` and `plan` stay core columns, which the operators' console lists without the module.
`api/tests/test_community.py` runs the core without it; `api/tests/plugin.py` gives the core's multi-tenant
tests a test-only tenant lifecycle where no module provides one (the public core). Its console pages are in the
module too (`modules/cloud/web`, with its cards, tabs and call to action in the core's pages through its slot
file); they call the core's typed client (`API_CALLS`), which names their routes, so the UI/MCP parity test
counts the cloud module's tools by name. Its docs are in its own repository.

### Checking settings against the core's (interface 1.6)

`Module.check(settings, module_settings)` runs when the app is created, with the core's settings and the
module's loaded ones; a `ValueError` stops the start like an invalid setting (the message, never a value).
The cloud module refuses a live Stripe key off the production hosts, and signup on a single-tenant
installation or without `TEMPA_TOKEN_SECRET`.

### MCP urls of the environment (interface 1.5)

`Module.mcp_urls(settings)` returns `{<endpoint name>: <url>}` that the module adds to the home tenant's MCP
endpoint urls from the environment, from its loaded settings. `TEMPA_MCP_URLS` wins for an endpoint it names,
and the tenant's own `mcp_urls` setting wins over both. The cloud module maps the deprecated
`TEMPA_SECOND_BRAIN_MCP_URL` to its endpoint this way until Devleaps' environments set `TEMPA_MCP_URLS`.

### Edition and features (interface 1.2)

`/.well-known/tempa.json` and `GET /v1/me` report what the installation runs (TEMPA-320), so the console, the
CLI and the MCP server show only what is there:

```json
{
  "edition": "cloud",
  "modules": [{ "id": "cloud", "version": "v0.43.0", "licence": "active" }],
  "features": ["billing", "multi_tenant", "partners", "plans", "signup"],
  "licence": { "state": "none", "expires": null, "grace_ends": null }
}
```

- `edition`: the highest `Module.edition` among the active modules (`community` < `enterprise` < `cloud`);
  `community` without any. A module with `edition=None` is an add-on and changes nothing.
- `modules`: the active modules in id order with their versions; a module inside the core image
  (`version=CORE_VERSION`, today the cloud provider) reports the server's version. `licence` is the module's
  state under the licence (interface 1.3): `active`, `grace` or `read_only`.
- `features`: every active module's `Module.features`, sorted. A feature names a screen or an action a client
  hides when it is missing. A module the licence does not let run is not active, so its features are absent.
- `licence`: the licence's state and dates ([licence.md](licence.md)); never the licence, its id or customer.

The MCP server only has the tools of active modules (`mcp_tools`), so `tools/list` already matches.

tempa-web shows a module's menu items and slot links only where the installation has their `feature`
(`hasFeature` in `web/src/lib/nav.ts`; an older API that reports no features hides nothing). The core's own
pages ask for no module feature: what a module adds to them, it adds through its slots, and a build without the
module has neither the slot nor its pages, so no link leads nowhere. The first-run checklist's steps come from the
API, which leaves out what the installation lacks. The operator console's Tenants list and a tenant's page stay
in the core (the support view, operator settings, telemetry deletions).

### The licence (interface 1.3)

`Module.licence_feature` names what the licence file must list in its `modules` for the module to run; a
module with `edition="enterprise"` needs a licence under its own id when it leaves this out. Any other module
needs none. A module with `grants_licences` (interface 1.4: the cloud module) licenses every other module
instead. Without a valid licence (or such a module) a module that needs one is not loaded (one log line says why). After the licence
expired and its grace ended, its routes answer reads and 403 to every change, and its loops stop. The core never
depends on the licence. Format, states and issuing: [licence.md](licence.md).

## Versions of the interface

`API_VERSION` is `major.minor`. A new minor version only adds to the interface; a new major version may break
it. A module loads when its `api_version` has the core's major version and a minor version no newer than the
core's. Any other module is **left out** with one log line, and tempa-api starts without it:

```text
module evidence 1.2.0 is not loaded: built for module interface 2.0, this tempa-api has 1.0
```

## Broken modules stop the start

tempa-api does not start, with a `ModuleError` that names the module, when:

- an entry point does not import, or names something that is not a `Module`;
- an id is invalid, or two modules have the same id;
- `api_version` is not `major.minor`;
- the settings class has another prefix, takes a variable that is taken already, or does not validate;
- an MCP tool name is taken already.

A module that half works would be worse: a missing route or tool looks healthy and is not.

## Testing a module

The core's test suite has a sample module (`api/tests/sample_module`) that registers one of everything, and
`api/tests/test_modules.py` shows how to test each: `registered(MODULE)` around `create_app()` gives an app with
the module, the lifespan starts its loops, and `alembic_config(...)` with `command.upgrade(cfg, "head")` runs its
migrations against the test database.

A module of this repository keeps its tests in `modules/<id>/tests`. Its `conftest.py` loads the core's fixtures
(`pytest_plugins = ["tests.plugin"]`: the database, `app`, `client`, `published`, `no_installed_modules`), and
they run from `api/` with the core's (`uv run pytest ../modules/evidence/tests`, or the whole suite). Test the
module installed (the dev environment has it), without any module (`no_installed_modules`: Community), and with
and without a licence (`tests.licence_helpers.throwaway_licence`); the evidence module's
`tests/test_evidence_module.py` is the example. Test module basenames stay unique across the core and the
modules.
