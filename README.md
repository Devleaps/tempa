<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/Tempa-visuals/lockup/svg/tempa-lockup-red-white.svg">
  <img src="docs/Tempa-visuals/lockup/svg/tempa-lockup-red-forest.svg" alt="Tempa" height="42">
</picture>

# Tempa

Tempa is a control plane for AI coding agents. Every developer keeps their own coding harness and AI
subscription (Claude Code, GitHub Copilot, Codex, Gemini CLI, Antigravity), and the whole organisation works
with the same standards, skills, guardrails, company context and insight:

- **Config as code.** Standards, skills, commands, subagents, MCP endpoints and policies live in a Git repo (or
  in drafts in the console), arranged as a tree of organisation, teams and repos ([config.md](docs/config.md));
  start one from the template [Devleaps/tempa-config-template](https://github.com/Devleaps/tempa-config-template).
- **Signed profiles.** tempa-api resolves what applies to a repo and signs it; the `tempa` CLI and the plugins
  render it into each harness without touching the repo's committed files ([profiles.md](docs/profiles.md)).
- **Guardrails.** Every tool call is checked against Rego policies, locally and on the server, and a refusal says
  why ([policies.md](docs/policies.md), [when-tempa-says-no.md](docs/when-tempa-says-no.md)).
- **Company context.** MCP servers reach developers through one proxy, with per-node allowlists and per-user
  sign-in ([mcp.md](docs/mcp.md)).
- **Insight.** Telemetry over OpenTelemetry, pseudonymous by default, into KPIs and an audit log
  ([telemetry.md](docs/telemetry.md), [kpis.md](docs/kpis.md), [audit.md](docs/audit.md)).

Run it yourself with [docs/self-hosting.md](docs/self-hosting.md) (Docker Compose, Helm, Terraform for Azure
Container Apps). Every setting is in [docs/configuration.md](docs/configuration.md). Devleaps also runs Tempa as a
hosted service, Tempa Cloud; its enterprise modules plug into this core ([docs/modules.md](docs/modules.md)).

Contributions are welcome: read [CONTRIBUTING.md](CONTRIBUTING.md) (contribution terms, sign-off) and
[CLAUDE.md](CLAUDE.md) (the layout and conventions, for people and coding agents alike). Report security
problems as described in [SECURITY.md](SECURITY.md).

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 20 or newer (22 for the web app) and pnpm 10 (`corepack enable`)

```sh
make install
```

## Run each part locally

### API

With Docker, the whole API stack (Postgres included):

```sh
docker compose up -d --build postgres
docker compose run --rm migrate
docker compose up api            # http://localhost:8000/.well-known/tempa.json
```

The stack's migrations run as `tempa_owner`, the owner of the database `tempa_app` (both created by the
`postgres-init` service), and grant the app role `tempa_app`; the API connects as `tempa_app`, which may read
and write rows but not change the schema (TEMPA-172). Neither is a superuser or BYPASSRLS, so row-level
security applies and `/readyz` reports `"rls": "enforced"` and `"db_role": "app"` (the compose stack sets
`TEMPA_READYZ_DETAILS`; on a deployed installation operators read them at `GET /v1/operator/health`, TEMPA-232).

Or against any Postgres 16 with the `ltree` extension available. Connect as a role without superuser or
BYPASSRLS, otherwise row-level security is skipped (`/readyz` then reports `"rls": "bypassed"`):

```sh
cd api
export TEMPA_DATABASE_URL=postgresql+psycopg://tempa_owner:tempa@127.0.0.1:5432/tempa_app
uv run alembic upgrade head
uv run uvicorn tempa_api.main:app --reload --port 8000
```

Tests that need a database run when `TEMPA_TEST_DATABASE_URL` points at a throwaway Postgres; they are
skipped otherwise. The schema is rebuilt from the migrations at the start of every test run.

```sh
TEMPA_TEST_DATABASE_URL=postgresql+psycopg://tempa:tempa@127.0.0.1:5432/tempa_test uv run pytest
```

Settings come from `TEMPA_*` environment variables (see `api/tempa_api/config.py`). New migration:
`uv run alembic revision --autogenerate -m "..."`.

### Web

```sh
pnpm --filter @tempa/web dev     # http://localhost:3100
```

### CLI

```sh
pnpm --filter @devleaps/tempa build
node client/dist/tempa.js --help
```

Commands, files and endpoint selection: [docs/cli.md](docs/cli.md).

## Install Tempa in Claude Code

For developers, the full guide is [docs/install.md](docs/install.md):

```sh
claude plugin marketplace add Devleaps/tempa-claude-code
claude plugin install tempa@devleaps          # the plugin carries the tempa CLI
# then in Claude Code: /tempa:login           (and /tempa:install-cli for tempa in your terminal)
```

A terminal-only CLI is still on GitHub Packages: `npm i -g @devleaps/tempa` (see docs/install.md for `~/.npmrc`).

## Checks

```sh
make lint
make test
```

CI runs the same checks on every pull request.

## Releases and support

Semantic versions, in three channels: `edge` (every merge to `main`), `stable` (an edge release promoted about once
a month, after it ran on Tempa Cloud) and `lts` (a `release/X.Y` line that gets fixes for 12 months; a new one every
6 months, from 1.0.0 on). Pin a version in production. The channels, the support policy and how to verify a release
are in [docs/releases.md](docs/releases.md); security fixes follow [SECURITY.md](SECURITY.md#supported-versions).

## Licence

The Tempa core in this repository is licensed under the
[European Union Public Licence v. 1.2](LICENSE) (EUPL-1.2), © Devleaps B.V.

- Every file's copyright and licence is recorded in [`REUSE.toml`](REUSE.toml), following the
  [REUSE specification](https://reuse.software/); the licence texts are in [`LICENSES/`](LICENSES). CI checks it
  with `uvx reuse lint`.
- Third-party files keep their own licence: the self-hosted web fonts are under the SIL Open Font Licence 1.1
  (`web/src/fonts/`). The published plugin repositories (`plugins/repos/`) carry the core's EUPL-1.2.
- Tempa's enterprise modules (such as the Evidence module) and Tempa Cloud, the hosted service Devleaps runs, are
  not part of the core and are not licensed under the EUPL-1.2.
- The EUPL-1.2 gives no right to use the Tempa name or logo as a trademark (Article 5); they stay with Devleaps.
