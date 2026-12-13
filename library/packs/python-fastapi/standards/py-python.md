---
description: Python tooling with uv, ruff, mypy and pytest, and how to write the code
---

# Python

Applies to every Python repository. The user's instructions win; otherwise these rules beat generic habits.

## Tooling

- **uv for everything**: `uv add`, `uv remove`, `uv sync`, `uv run`. Never pip, poetry, pipenv or a
  hand-made virtualenv; the `py_uv` guardrails refuse them. In a uv workspace use `uv sync --all-packages`: a
  plain sync can install nothing and let mypy pass on `Any`.
- **ruff** for lint and format, **mypy** in strict mode, **pytest** (not unittest), all through `uv run`.
- CI runs exactly what you run locally: `uv run pytest -q`, `uv run ruff check .`,
  `uv run ruff format --check .`, `uv run mypy <packages>`. Green tests do not mean typed: run mypy too.
- One supported Python version per repository, pinned in `pyproject.toml` (`requires-python`) and
  `.python-version`.
- Configuration comes from the environment (pydantic-settings), never from code; an invalid or missing
  required setting fails at startup.
- New dependencies: prefer well-known packages that have been around for a while (the guardrails refuse
  packages younger than a year), and add them with `uv add` so the lock file follows.

## Code

- **Keep it simple.** The simplest thing that works; no abstractions "for later", no class where a function
  will do.
- Type every function and class, including `-> None`. Prefer Pydantic models or dataclasses over raw dicts
  at boundaries.
- Keep pure logic (rules, calculations, resolvers) free of I/O so it can be tested without mocks.
- Name things well and comment only the non-obvious *why*. Keep existing comments.
- Imports at the top of the module; no imports inside functions unless they break a real cycle.
- Guard clauses and early returns; the happy path last.
- Scripts that are not part of the package live in `scripts/` and run with `uv run scripts/<name>.py`.

## Tests

- pytest with fixtures and factories; tests live in `tests/`, fully typed, with unique module names.
- Run them with `uv run pytest`, never a test file directly.
- Test against the real database where the behaviour depends on it, and skip cleanly when it is not
  available (the `py-postgres` standard).
