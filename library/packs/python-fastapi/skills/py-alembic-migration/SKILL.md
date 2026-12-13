---
name: py-alembic-migration
description: Write, review and verify an Alembic migration for a Postgres schema or data change. Use when a SQLAlchemy model changes, a table, column, index or constraint is added or removed, or existing rows must be rewritten.
---

# Alembic migration

A migration is a deployment of its own: it runs against live data, possibly while the old version of the app
still serves traffic. Make it safe to run, safe to run twice where possible, and reviewable.

## 1. Plan

- Write down what changes and whether the running (old) app keeps working during and after the migration.
  If it does not, split the change: first make the schema accept both versions, deploy the app, then remove
  the old shape in a later release.
- Find the current head: `uv run alembic heads`. If another open branch also adds a migration, agree the
  order before both merge; two heads fail the deployment.

## 2. Write

- Change the SQLAlchemy models first, then generate: `uv run alembic revision --autogenerate -m "<what>"`.
- **Read the generated file line by line.** Autogenerate misses renames (it drops and adds), server defaults,
  enum changes and data; fix the operations by hand.
- Data changes go in the same migration as plain SQL through `op.execute`, in batches for large tables.
- Large or busy tables: create indexes with `postgresql_concurrently=True` inside
  `with op.get_context().autocommit_block():`; add `NOT NULL` through a `CHECK ... NOT VALID` constraint that
  is validated afterwards; never rewrite a big table in one transaction.
- Write `downgrade()` when it can restore the schema; when it cannot (data is gone), raise with a message
  instead of pretending.

## 3. Verify

- Run it against a local or test database that has data in the affected tables:
  `uv run alembic upgrade head`, then `uv run alembic downgrade -1` and `upgrade head` again where a
  downgrade exists.
- `uv run alembic check` reports no differences between the models and the migrations.
- Add or extend a test that runs against real Postgres for the behaviour the migration enables (a
  constraint that must refuse, a default, a backfilled value).

## 4. Ship

- Say in the pull request what the migration does, how long it may take on production data, whether it
  locks a table, and in which order to deploy it relative to the app.
- Never run a migration against production by hand from an agent session; the deployment pipeline runs it.
