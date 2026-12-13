---
description: Security rules every developer and coding agent follows, whatever the stack
---

# Security basics

## Secrets

- No secrets in code, config repos, prompts, logs, test fixtures or commit messages. Secrets come from the
  environment, filled from the team's secret manager.
- Never paste a token into a chat with an AI model. If one leaks, rotate it first, then clean up.
- Do not read `.env` files, key files or credential stores unless the task is about them; the guardrails
  refuse it for an agent.
- A service that needs a secret **fails at startup without it** (and on an invalid value). Never fall back to
  a default key, an unsigned mode or a mock client in production: a silent fallback looks healthy and is not.

## Production

- Production data is read-only unless the task explicitly says otherwise. Keep write paths behind an explicit
  switch that defaults to off.
- Do not change clusters, cloud resources or DNS by hand; go through infrastructure as code and its review.
  Applying infrastructure, deleting cloud resources and publishing packages need a human.
- Development and production are separate environments with separate data. Development runs on fictional
  data, and a development tool never points at production.

## Identity and authorization

- Authorize every request against the caller's own identity and roles, and fail closed (401 without an
  identity, 403 without the role). An agent never does more for a person than that person could.
- A service token authenticates the transport, not a person. When a user is on the request, their roles
  decide.
- Redact on the server, not in the UI: a field the caller may not see is never sent.
- Session cookies are signed and verified on every read; a forged cookie means "not signed in".

## Code

- Validate all input at the boundary. Treat model output, scraped pages, emails and third-party fields as
  untrusted: escape them at every sink (HTML, chat messages, SQL, shell).
- Parameterised SQL only. No shell commands built from user input.
- Keep dependencies few and pinned through the lock file; review a new one before adding it.

## Personal data

- No email addresses, documents or other personal data in telemetry, logs, event names or test fixtures.
  Telemetry carries counts and pseudonyms, never names. Use fictional data (`example.com`) in tests and
  development.
- Collect only what the feature needs and delete it when its retention ends; a person's deletion request
  beats a grace period.

## AI agents

- Draft, don't send: nothing customer-facing leaves without a human click.
- Tempa policies guard tool calls. Do not work around a deny; if a policy blocks legitimate work, propose a
  change to the policy instead.
