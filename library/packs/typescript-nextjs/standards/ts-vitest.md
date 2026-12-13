---
description: Testing TypeScript with vitest, Testing Library and a real database
---

# Testing with vitest

## Setup

- vitest for unit and integration tests, with `environment: "node"` by default and `jsdom` (or `happy-dom`)
  only for files that render components.
- Tests sit next to the code (`thing.test.ts`) or in `test/`, as the repository already does; typed like
  production code and checked by `tsc`.
- `pnpm test` (or the repository's script) runs the whole suite once, the same way CI does; watch mode is for
  local work only.

## What and how

- One behaviour per test, named after what should happen. Arrange, act, assert.
- Test modules through their public functions. Inject dependencies and pass fakes you own; use `vi.mock`
  only for modules you do not own and cannot run.
- Stores with an in-memory twin for fast unit tests keep it in real parity with the database version, and
  the database version gets its own tests against a real Postgres (driver types, constraints, concurrency).
  Those skip cleanly when no database is configured; CI always provides one.
- Mock the network at the edge (MSW or an injected `fetch`); never call a real external service.
- Time: `vi.useFakeTimers()` and `vi.setSystemTime()` instead of real waits; no `sleep` to make a test pass.
- Components: `@testing-library/react` with `user-event`, queried by role and label.

## Keeping tests honest

- A bug fix starts with a failing test.
- Never weaken an assertion, skip a test or raise a timeout to get green; find out why it fails.
- Coverage is a signal, not a goal: assert behaviour, not lines.
- End-to-end tests (Playwright) prove a few critical flows in a real browser; they do not replace unit tests.
