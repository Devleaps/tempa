---
description: "Spring Boot 3 services: configuration, web, data, security and operations"
---

# Spring Boot 3

## Configuration

- Spring Boot 3 on Java 21, managed by the Boot BOM; do not override versions of managed dependencies
  without a reason in a comment.
- Typed configuration with `@ConfigurationProperties` records and `@Validated`; the application fails at
  startup on a missing or invalid value. Secrets come from the environment, never from a committed
  `application.yml`.
- Profiles for environments only (`local`, `test`); no business logic behind `@Profile`.

## Web

- `@RestController` methods stay thin: validate (`@Valid` request records), authorize, call one service
  method, map the result. The rules live in services that know nothing about HTTP.
- Errors as RFC 9457 problem details (`ProblemDetail`, `spring.mvc.problemdetails.enabled=true`) from one
  `@RestControllerAdvice`: 400 invalid input, 401, 403, 404, 409 conflict, 422; never a stack trace.
- Request and response bodies are records, separate from JPA entities. Never return an entity from a
  controller.
- The OpenAPI document (springdoc) is the contract; additive changes only on a live API.

## Data

- Spring Data JPA (or JDBC) with **Flyway or Liquibase** migrations; `spring.jpa.hibernate.ddl-auto=validate`,
  never `update` or `create` outside throw-away tests.
- `@Transactional` on service methods, not controllers or repositories; read-only transactions for reads.
  Keep transactions short and free of remote calls.
- Watch for N+1 queries: fetch joins or entity graphs where a list needs associations; enable SQL logging in
  tests when in doubt. `open-in-view` is off.
- Optimistic locking (`@Version`) on entities that people edit concurrently.

## Security

- Spring Security with a `SecurityFilterChain` bean; deny by default, then open what is public.
- Method security (`@PreAuthorize`) for rules that depend on the resource, checked against the caller's own
  roles; a service account never stands in for a user.
- CSRF stays on for cookie sessions; CORS lists the origins that need it.

## Operations

- Actuator with only `health`, `info` and `prometheus` exposed, liveness and readiness probes separate
  (`management.endpoint.health.probes.enabled=true`).
- Structured (JSON) logs with a correlation id; no personal data in logs or metrics labels.
- Container images built with buildpacks or a layered jar, running as a non-root user, with memory limits the
  JVM knows about (`-XX:MaxRAMPercentage`).
- Graceful shutdown on (`server.shutdown=graceful`).
