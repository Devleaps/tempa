---
description: "What to test, against what, and with which data"
---

# Testing

## What

- Every acceptance criterion has a test or a written manual check. A bug fix starts with a failing test that
  reproduces it (the `baseline-bugfix-workflow` and `baseline-tdd-workflow` skills).
- Test behaviour through the public interface (an API route, a CLI command, a pure function), not private
  helpers. One reason to fail per test; the name says what should happen.
- Cover the boundaries that hurt: authorization (a role that must be refused), validation, conflicts, empty
  and maximum sizes, time zones, idempotent retries.

## Against what

- Pure logic (rules, calculations, resolvers) gets fast unit tests with no I/O and no mocks.
- Use the real database for anything the database decides: value types, constraints, locking and
  concurrency, migrations. An in-memory stand-in cannot catch these.
- Tests that need a database or another service skip cleanly when it is not configured, and CI always
  provides it.
- Mock only what you do not own and cannot run (third-party APIs, the model). Never call a real external
  service from a test.
- An end-to-end test proves the whole chain once; it does not replace unit and integration tests.

## Data

- Fictional data only (`example.com`, invented people and companies). Never real customer data, not even
  anonymised by hand.
- Namespace fixture rows per test file and clean them up before and after each test, so tests can run in
  parallel.
- Dates relative to "today", never hard-coded ones that rot.

## CI

- CI runs the same commands as your machine (lint, types, tests, build). A red build is fixed before new work
  starts.
- Do not skip or delete a failing test to get green; fix it, or mark it with the issue that will.
- Flaky tests are bugs: find the shared state or the timing assumption.
