# Tempa

Tempa is a control plane for AI coding agents: it pushes standards, workflows, guardrails and company context
into every developer's own coding harness (Claude Code first), and collects telemetry back. This file is the
guide for anyone working on the code, people and coding agents alike; [README.md](README.md) explains what Tempa
is, [CONTRIBUTING.md](CONTRIBUTING.md) the contribution terms and the sign-off, and `docs/` the behaviour of each
part (start with [docs/config.md](docs/config.md), [docs/profiles.md](docs/profiles.md) and
[docs/policies.md](docs/policies.md)).

Devleaps' maintainers plan their work in `docs/backlog/`, which only their internal repository has; read
`docs/backlog/CLAUDE.md` before picking up a story there. Issues and pull requests reference story ids such as
`TEMPA-123`; outside contributors do not need them.

## Layout

| Path       | What                                                                                       |
| ---------- | ------------------------------------------------------------------------------------------ |
| `api/`     | tempa-api: FastAPI control plane (Python 3.12, uv)                                         |
| `web/`     | tempa-web: Next.js admin UI and its backend-for-frontend                                   |
| `client/`  | `tempa` CLI (Node 20+, TypeScript), bundled to `client/dist/tempa.js`                      |
| `plugins/` | One plugin source: `core/` plus `overlays/<harness>/`, built per harness                   |
| `schema/`  | JSON Schemas shared by api, client and web; types are generated from them                  |
| `library/` | The starter library: packs of standards, skills and policies                               |
| `deploy/`  | Helm chart, Docker Compose and Terraform installs, OTEL Collector config, ClickHouse views |
| `docs/`    | How each part works, install and operations docs, spikes                                   |

Enterprise modules plug into the core through `tempa_api.modules` ([docs/modules.md](docs/modules.md)); the core
runs and passes its tests without any.

## Commands

| Task                 | Command                                                                                      |
| -------------------- | -------------------------------------------------------------------------------------------- |
| Install everything   | `make install`                                                                               |
| Lint and type checks | `make lint`                                                                                  |
| All tests            | `make test`                                                                                  |
| API only             | `cd api && uv run pytest`, `uv run ruff check .`, `uv run mypy tempa_api tempa_config tests` |
| Client / web only    | `pnpm --filter @devleaps/tempa test`, `pnpm --filter @tempa/web dev`                         |
| Build the CLI        | `pnpm --filter @devleaps/tempa build`                                                        |

API tests that need a database run when `TEMPA_TEST_DATABASE_URL` points at a throwaway Postgres 16
([README.md](README.md#api)); they are skipped otherwise.

## Conventions

- Python: ruff (lint and format), mypy strict, pytest. Keep pure logic (resolver, validator, policy combining)
  free of I/O so it is easy to test.
- TypeScript: strict, ESLint flat config at the root, Prettier, vitest. Use `import type` for types.
- One topic per branch and pull request, Conventional Commits. The person who submits a change signs off its
  commits (CONTRIBUTING.md); a coding agent never adds a `Signed-off-by` line, only a `Co-Authored-By` trailer.
- Never write Tempa files into a repo's committed tree; rendered files go in `.git/info/exclude`.
- No secrets in code or config. Settings come from the environment (`TEMPA_*`, docs/configuration.md, which
  `scripts/gen-config-reference.py` generates from `api/tempa_api/config.py`).
- Test data is fictional: `example.com` and `example.org` addresses and hosts, made-up people and companies.
- Do not change the open source `Devleaps/agent-policies-server` from here; code copied from it lives in
  `api/policy/` with a note of origin.
- CI runs on a pull request only the jobs whose files it touches (`scripts/ci-changes.sh`; a push to `main` runs
  everything). A test or build that starts reading files from another top-level directory adds that path to
  the job's pattern there.
