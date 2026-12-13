---
name: py-fastapi-endpoint
description: Add or change a FastAPI endpoint test first, with its models, authorization, errors and docs. Use when an API route is added, its input or output changes, or a new role may call it.
---

# FastAPI endpoint

## 1. Design the contract

- Method, path, request and response models, the role that may call it and every error status
  (the `py-fastapi` standard). Reuse existing models and naming; check the OpenAPI schema for neighbours.
- Decide whether it is safe to call twice. A write that a client or webhook may repeat dedupes on a natural
  key.

## 2. Tests first

Write failing tests through the HTTP interface (FastAPI's `TestClient` or an `httpx` client), one behaviour
each:

- the happy path, with the response body checked against the model;
- authorization: no identity is 401, a caller without the role is 403, a caller outside its scope gets
  nothing it may not see;
- validation: a missing or malformed field is 400 or 422 with a useful message;
- conflicts and missing records: 409 and 404;
- what the database decides (constraints, concurrency) against real Postgres.

Run them with `uv run pytest -q <test file>` and see each fail for the right reason.

## 3. Build

- Pydantic v2 models for input and output; a thin handler that authorizes and calls one service function; the
  rules in the service, free of HTTP so they can be tested on their own.
- `def` unless the handler awaits async I/O.
- A schema change goes in an Alembic migration (the `py-alembic-migration` skill).

## 4. Finish

- `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy <packages>`.
- Document the endpoint (summary, role, errors) in the route and wherever the project lists its API.
- If the change is breaking, keep the old shape as a deprecated alias and say in the pull request when it can
  go.
