---
description: Building HTTP APIs with FastAPI and Pydantic v2
---

# FastAPI

## Handlers

- **Prefer `def` over `async def`.** FastAPI runs sync handlers in its thread pool. Use `async def` only with
  async drivers or real concurrent I/O, and never do blocking work (CPU, sync clients) inside an
  `async def` route: it stalls the event loop and the health probe with it.
- Pydantic v2 models for request and response bodies; declare `response_model` or the return type so the
  response is filtered and documented.
- Dependencies through `Annotated[..., Depends(...)]` aliases (settings, database session, current user);
  lifespan context managers, not `@app.on_event`.
- Keep handlers thin: they parse, authorize and call a service function. One service layer, so a REST route,
  a background job and an MCP tool share the same rules.

## Errors and status codes

- Expected errors are `HTTPException` with a specific status: 400 invalid input, 401 no identity, 403 missing
  role or outside the caller's scope, 404 not found, 409 conflict (duplicate, wrong state), 422 understood but
  cannot be done, 503 a dependency is not configured or down. Log the details on the server and return a
  message that helps the caller.
- Never return a stack trace or a database error to the client.

## Security

- Authorize every route against the caller's identity and roles; fail closed. A service token never silently
  stands in for a user.
- Validate every body, path and query parameter with Pydantic; constrain sizes and formats.
- CORS lists the origins that need it, never `*` with credentials.

## Contract

- The OpenAPI schema is the contract: name operations, document roles and errors on each route, and generate
  clients from it.
- Additive changes only on a live API. To rename, add the new name and keep the old one as a deprecated alias
  until every caller has moved.
- Lists are filtered and paged on the server (`limit` and a cursor); large binaries get their own download
  endpoint instead of riding along in list or detail responses.
- Writes that clients or webhooks repeat are idempotent: dedupe on a natural key and return the existing
  record.

## Operations

- `/healthz` (the process) and `/readyz` (its dependencies) are separate probes.
- Run with uvicorn behind the platform's proxy; trust forwarded headers only from that proxy.
- Structured logs with a request id; no personal data or secrets in them.
