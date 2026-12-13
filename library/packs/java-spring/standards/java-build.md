---
description: "Maven and Gradle hygiene: wrappers, pinned versions, reproducible and checked builds"
---

# Maven and Gradle

## Wrapper and versions

- Always build through the committed wrapper (`./mvnw`, `./gradlew`), never a globally installed Maven or
  Gradle; the wrapper pins the build tool's version (and its checksum for Gradle,
  `distributionSha256Sum`).
- Dependency versions in one place: the Spring Boot BOM plus `<dependencyManagement>` (Maven) or a version
  catalogue `gradle/libs.versions.toml` (Gradle). No versions scattered across modules, no dynamic versions
  (`+`, `LATEST`, ranges).
- Gradle: dependency locking or verification metadata (`gradle/verification-metadata.xml`) where the project
  uses it; Maven: the Enforcer plugin with `requireUpperBoundDeps` and `dependencyConvergence`.

## Dependencies

- Add a dependency only with a reason; prefer the JDK and what Spring already brings.
- Scopes right: test libraries in `test` / `testImplementation`, annotation processors in their own
  configuration, nothing on the runtime classpath that only the build needs.
- `./mvnw dependency:tree` or `./gradlew dependencies` before and after a change shows what really came in.
  Check new dependencies for known vulnerabilities (OWASP Dependency-Check, OSV-Scanner or the platform's
  alerts).

## The build

- `./mvnw verify` or `./gradlew build` runs everything CI runs: compile with warnings visible, format check,
  static analysis, unit and integration tests. CI uses the same command.
- Compiler: `-parameters` (Spring needs it), `-Xlint:all`, and warnings fixed rather than suppressed.
- Reproducible artifacts (`project.build.outputTimestamp` for Maven, `isReproducibleFileOrder` and
  `isPreserveFileTimestamps = false` for Gradle).
- Multi-module: a module depends on another's API, never on its internals; no cycles.
- Never `-DskipTests` or `-x test` to get a build through; never deploy or publish from a laptop
  (`deploy` and `publish` run in the release pipeline).
