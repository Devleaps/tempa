---
description: Modern Java 21 code that is simple, null-safe and easy to test
---

# Java 21

## Language

- Java 21 (LTS), set once in the build (`maven.compiler.release` or the Gradle toolchain), never per module.
- **Records** for data carriers (DTOs, value objects, events); classes for behaviour. No Lombok in new code:
  records, constructors and the IDE cover what it did.
- **Sealed interfaces and pattern matching** (`switch` with record patterns) for closed sets of cases, so the
  compiler reports a case that is not handled.
- `var` for local variables when the type is obvious from the right-hand side, not otherwise.
- Text blocks for multi-line strings (SQL, JSON in tests).
- Virtual threads (`spring.threads.virtual.enabled=true` or `Executors.newVirtualThreadPerTaskExecutor()`) for
  blocking I/O at scale; never `synchronized` around blocking calls in that code (it pins the carrier thread),
  use a `ReentrantLock`.

## Nulls and errors

- No `null` in public APIs: return `Optional` for "maybe absent", an empty collection for "none". Never
  `Optional` as a field or parameter.
- Validate arguments at the boundary (`Objects.requireNonNull`, Bean Validation on request bodies) and fail
  fast with a clear message.
- Unchecked exceptions for programming and business errors, each a specific type; never catch `Exception` to
  log and continue. Translate to HTTP status codes in one place.

## Design

- Constructor injection only, `final` fields, no field injection. A class with more than about five
  dependencies is doing too much.
- Package by feature (`orders`, `billing`), not by layer; keep the public surface of a package small
  (package-private by default).
- Immutable by default: `List.of`, `Map.copyOf`, records. Defensive copies at boundaries.
- `java.time` only (`Instant` for moments, `LocalDate` for dates), with an injected `Clock` so tests control
  time. Money is `BigDecimal` with an explicit scale and rounding, never `double`.
- Logging through SLF4J with placeholders (`log.info("Order {} paid", id)`), no personal data or secrets.

## Style

- One formatter for the whole repository (google-java-format, Spotless or the project's choice), enforced in
  the build; Error Prone or SpotBugs where the project runs them.
- Name things for what they do; comment the non-obvious *why*.
