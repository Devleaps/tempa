---
description: Testing Java and Spring Boot with JUnit 5, AssertJ and Testcontainers
---

# Testing Java and Spring

## Tools

- JUnit 5 (Jupiter), AssertJ for assertions, Mockito only for what you do not own.
- **Testcontainers** for the real database, message broker or cache; never H2 or an embedded stand-in for a
  database whose behaviour matters (types, constraints, locking, migrations). Use `@ServiceConnection` so
  Spring wires the container.
- WireMock (or MockWebServer) for HTTP services you call; never call a real external service from a test.

## Levels

- **Unit tests** for domain logic and services: plain JUnit, constructors with fakes, no Spring context. They
  are most of the suite and run in milliseconds.
- **Slice tests** (`@WebMvcTest`, `@DataJpaTest` with Testcontainers, `@JsonTest`) for one layer: request
  mapping, validation, error mapping, queries.
- **Integration tests** (`@SpringBootTest` with Testcontainers) for a few end-to-end paths, including the
  migrations against a fresh database.
- Reuse one application context: avoid `@MockBean`/`@MockitoBean` variations and `@DirtiesContext` that force a
  new context per class.

## How

- One behaviour per test, named after it (`rejectsAnOrderWithoutLines`); `@DisplayName` or nested classes
  where that reads better.
- Cover the refusals: 401 and 403 for each secured endpoint, validation errors, conflicts.
- Control time with an injected `Clock`; no `Thread.sleep` (Awaitility for asynchronous results).
- Test data through builders or factories with fictional values; each test creates what it needs and does
  not depend on order.
- Never `@Disabled` a failing test without an issue reference; never weaken an assertion to get green.

## In the build

- Unit and slice tests in `test` (Surefire / `test`), slower integration tests in `integrationTest`
  (Failsafe / a separate Gradle source set), both in CI.
- JaCoCo coverage is reported, not chased; mutation testing (PIT) on core domain logic where tests look thin.
