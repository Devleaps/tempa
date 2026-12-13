# Contributing to Tempa

Thank you for helping. Tempa is open source under the [EUPL-1.2](LICENSE), maintained by Devleaps B.V. (see
[GOVERNANCE.md](GOVERNANCE.md)). This page has the terms under which we accept contributions, how to sign off
your commits, and how to build and test the project.

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately, as
described in [SECURITY.md](SECURITY.md), never in a public issue or pull request.

## Contribution terms

By contributing to this project (code, documentation, tests, configuration or anything else), you agree to the
following terms:

1. **Licence.** Your contribution is licensed under the EUPL-1.2, like the rest of the project.
2. **Additional rights for Devleaps.** You also give Devleaps B.V. a worldwide, royalty-free, non-exclusive,
   perpetual and irrevocable licence to use, change, sublicense and distribute your contribution under other
   terms, including in its commercial products. Devleaps keeps every accepted contribution available under the
   EUPL-1.2.
3. **Your right to contribute.** The contribution is your own work, or you have the right to submit it (with your
   employer's permission where needed), and contains no third-party material under conflicting terms.
4. **Patents.** You grant the same rights for any patent claims of yours that the contribution needs.
5. **You keep your copyright.**
6. **No obligations.** Devleaps does not have to accept a contribution; you give it as is.

By adding a `Signed-off-by` line to your commits, you certify the Developer Certificate of Origin 1.1
(https://developercertificate.org/) and you agree to the contribution terms above.

## Signing off your commits

Every commit in a pull request needs a `Signed-off-by` line with your name and the same e-mail address as the
commit's author:

```text
Signed-off-by: Jane Doe <jane@example.com>
```

Git adds it for you:

```sh
git commit -s                           # sign off a new commit
git commit --amend -s --no-edit         # sign off the last commit
git rebase --signoff origin/main        # sign off every commit of your branch
git push --force-with-lease             # then update the pull request
```

A check on every pull request fails when a commit has no sign-off that matches its author, and says which one.

Only a person can sign off. When an AI coding agent wrote part of a change, the person who submits it signs off
and takes responsibility for it; the agent may be named in a `Co-Authored-By` trailer, but never signs off.

## Before you start

- For a bug, open an issue with the steps to reproduce, what you expected and what happened.
- For a larger change (a new feature, a change to the config format, the API contract or the policy engine, a new
  dependency), open an issue with a short proposal first, so we agree on the direction before you build it.
- Small fixes (typos, docs, an obvious bug) can go straight to a pull request.

## Develop

What you need:

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 20 or newer (22 for the web app) and pnpm 10 (`corepack enable`)
- Docker, for the local API stack (Postgres) and the telemetry stack

```sh
make install                        # api (uv) and the pnpm workspaces
docker compose up -d --build postgres
docker compose run --rm migrate
docker compose up api               # http://localhost:8000/.well-known/tempa.json
pnpm --filter @tempa/web dev        # http://localhost:3100
pnpm --filter @devleaps/tempa build # the CLI: node client/dist/tempa.js --help
```

The layout:

| Path       | What                                                                      |
| ---------- | ------------------------------------------------------------------------- |
| `api/`     | tempa-api: FastAPI control plane (Python 3.12, uv)                        |
| `web/`     | tempa-web: Next.js admin UI                                               |
| `client/`  | `tempa` CLI (Node 20+, TypeScript), bundled to `client/dist/tempa.js`     |
| `plugins/` | One plugin source: `core/` plus `overlays/<harness>/`, built per harness  |
| `schema/`  | JSON Schemas shared by api, client and web; types are generated from them |
| `deploy/`  | OTEL Collector config and Helm values, ClickHouse views (telemetry)       |
| `docs/`    | Install, configuration and operations docs                                |

## Test

```sh
make lint   # ruff, ruff format and mypy (api); Prettier, ESLint and tsc (web, client)
make test   # pytest (api) and vitest (web, client)
```

- API only: `cd api && uv run pytest`, `uv run ruff check .`, `uv run mypy tempa_api tempa_config tests`. Tests
  that need a database run when `TEMPA_TEST_DATABASE_URL` points at a throwaway Postgres, for example
  `postgresql+psycopg://tempa:tempa@127.0.0.1:5432/tempa_test`; they are skipped otherwise.
- CLI only: `pnpm --filter @devleaps/tempa test`.
- After changing a file in `schema/`, run `make schema` and commit the generated code.

## Conventions

- Python: ruff (lint and format), mypy strict, pytest. Keep pure logic (resolver, validator, policy combining)
  free of I/O so it is easy to test.
- TypeScript: strict, ESLint flat config at the root, Prettier, vitest. Use `import type` for types.
- Commits follow [Conventional Commits](https://www.conventionalcommits.org) (`feat(api): ...`, `fix(web): ...`),
  imperative and lowercase, and are signed off.
- One topic per pull request, with tests for the new behaviour. Say in the description what changed, why, and how
  you tested it.
- No secrets in code, config or tests; use fictional data (`example.com`).
- Every file is covered by [`REUSE.toml`](REUSE.toml). A file that comes from elsewhere under another licence needs
  its own annotation there; `uvx reuse lint` checks it.

## Pull requests

CI runs lint, types, tests and builds, the REUSE check, and the sign-off check. A maintainer reviews the pull
request; it is merged when CI is green and the review is approved.
