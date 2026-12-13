---
description: "Maintainability, testability and security checks, scaled to the risk of the change"
---

# Code quality

A starting point, not a closed list. Quality means code that stays easy and safe to change; the tools only
serve that. If a better tool fits the stack or a check does not fit the project, use your judgment and say so
in the pull request.

## What good means

- **ISO/IEC 25010** is the vocabulary: maintainability (testability is part of it), security, reliability.
- **Maintainability rules of thumb** (a nudge, not a gate): short units with few branch points, at most four
  parameters, logic written once, loosely coupled modules, no more code than the job needs.
- **OWASP ASVS** is the checklist for authentication, authorization, input handling, sessions, cryptography
  and data protection. When a change touches one of those, name the chapter you checked in the pull request.
- **DORA** (deployment frequency, lead time, change failure rate, time to restore) is the outcome. Quality
  work that makes changes safer or faster is worth doing; work that only moves a metric is not.

## Fit the effort to the risk

| Change | At least |
|--------|----------|
| Copy, docs, config values | linter and formatter |
| Ordinary code | + types, tests for the new behaviour, the project's full CI |
| Auth, roles, outside input, money, personal data, migrations | + static analysis on the change, tests for the refusals, a security-minded review |
| A new dependency, container image, manifest or infrastructure code | + a dependency or infrastructure scan |

- Use what the project already runs first: CI, pre-commit hooks, its linter configuration. Propose a new tool
  only for a clear gap, in its own pull request and with the reason.

## Maintainability and testability

- Linter and formatter are clean before work is called done. Follow the existing configuration.
- Respect architecture rules where they exist (import restrictions, module boundaries), and propose one when
  boundaries are visibly drifting.
- Hotspots, code that is both complex and changed often, deserve the most care. Leave one a little better
  than you found it, within the scope of the task.
- Code that is hard to test is a design problem: inject dependencies instead of reaching for globals, keep
  pure logic apart from I/O, keep parameter lists short.
- Coverage is a signal, not proof. Never lower a coverage floor or a quality gate to get green, and do not
  weaken an assertion, widen a mock or add a sleep to make a test pass.

## Security tooling

The rules are in `baseline-security`; these tools check them.

- **Static analysis:** the linter's security rules first; Semgrep or CodeQL where they are set up.
- **Dependencies:** do not add a package with an open advisory. OSV-Scanner or the platform's dependency
  alerts show what is there. Prefer a few lines of code over a dependency for something trivial.
- **Secrets:** Gitleaks (or a similar scanner) in pre-commit and CI is the safety net; never writing a secret
  into code, config or tests is the defence.
- **Containers and infrastructure as code:** Trivy or Checkov for images, manifests and infrastructure code.

## When a check fails

- Fix the cause. A suppression names the specific rule and carries a comment saying why.
- Quality problems outside your task: report them in the pull request or as an issue instead of fixing them
  silently. Large unrequested refactors make review harder.
