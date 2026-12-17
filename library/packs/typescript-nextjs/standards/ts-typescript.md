---
description: TypeScript tooling and code for front ends and Node services
---

# TypeScript

## Tooling

- One package manager per repository, the one its lock file says (pnpm workspaces in monorepos is a good
  default). Never mix managers or commit a second lock file.
- TypeScript `strict: true` (with `noUncheckedIndexedAccess`), ESLint flat config, Prettier, vitest.
- Verify with the repository's own scripts, in CI's order: lint, typecheck, test, build (for example
  `pnpm lint && pnpm typecheck && pnpm test && pnpm build`).
- ESM. Node services use `.js` import specifiers so the compiled output runs as is.
- Pin the Node version (`engines` and `.nvmrc` or `.node-version`).

## Code

- No `any`: use `unknown` and narrow it. No `as` casts to silence the compiler; a cast is a claim the code must
  prove. No non-null `!` where a check fits.
- `import type` for types (ESLint `consistent-type-imports`).
- Validate data at every boundary (HTTP bodies, environment, storage, third-party responses) with a schema
  library such as Zod, and derive the types from the schema.
- Prefer plain functions and data over classes; keep side effects at the edges and pure logic testable.
- Errors: throw `Error` subclasses with a message that helps; never swallow an error, and never `catch` only to
  log and continue.
- Dependencies are injected (one `deps` object wired in `main.ts`), not imported singletons, so tests can
  replace them.
- Small modules with an explicit public surface; enforce boundaries with ESLint `no-restricted-imports`.

## Node services

- Validate body, query and params on every route (400 on failure); map a unique violation to 409.
- Configuration from the environment, validated at startup; the service refuses to start without a required
  secret.
- Numbers from the database driver can arrive as strings (`bigint`, `numeric`): convert them in the mapper and
  prove it with a test against the real database.
