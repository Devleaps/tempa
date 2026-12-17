---
description: "Postgres from Python: SQLAlchemy 2, Alembic migrations and the traps to avoid"
---

# Postgres

## Access

- SQLAlchemy 2 (typed `Mapped[...]` models, `select()` statements) with one session per request through a
  dependency. Parameterised queries only; never build SQL from strings.
- Keep large columns (`bytea`, big `JSONB`) out of list and detail queries; select `(col IS NOT NULL) AS
  has_x` instead.
- Dedupe with unique constraints, partial unique indexes over live rows (`WHERE deleted_at IS NULL`) and
  `INSERT ... ON CONFLICT`. Serialise concurrent writers with `SELECT ... FOR UPDATE` or an advisory lock when
  a check-then-insert cannot be one statement.
- Times are `timestamptz`, stored in UTC; money is `NUMERIC` or integer cents, never a float.

## Migrations

- Every schema change is an Alembic migration (the `py-alembic-migration` skill), reviewed like code. Never
  edit a migration that has shipped.
- Migrations run as their own deployment step (a job or an init container), not when the app imports.
- `alembic check` in CI keeps the models and the migrations in step.
- Destructive changes come in two releases: stop reading a column or table, then drop it.
- Large tables: add indexes `CONCURRENTLY` (outside a transaction), backfill in batches, and add `NOT NULL`
  through a `CHECK ... NOT VALID` constraint that is validated afterwards.
- Verify a data-rewriting migration against seeded data; an empty local table proves nothing.

## Tests

- Test against a real Postgres (a container or the CI service) for anything the database decides: types,
  constraints, locking, migrations. Skip cleanly when no database is configured.
- Each test cleans up its own rows, or runs in a transaction that is rolled back.

## Operations

- Connect over TLS with credentials from the environment. The application's role owns no more than it
  needs; migrations may run with a separate role.
- Audit tables are append-only: no update or delete grant for the application role.
- Take a backup (`pg_dump -Fc`) before any manual data operation, and never run one against production
  without a second person.
