---
name: baseline-pr-description
description: Write a pull request title and description from the branch's commits and diff, with the steps that were followed and their evidence. Use when opening or updating a pull request.
---

# Pull request description

When the `tempa` MCP server is there, call `work_step` with `review.pr-open` after the pull request is opened,
so the team's work board moves the work to review.

## Gather

1. `git log --oneline origin/main..HEAD` (or the pull request's base branch) for the commits.
2. `git diff --stat origin/main...HEAD` and the diff itself for what changed.
3. The issue the branch belongs to (branch name `<id>-<slug>`), and its acceptance criteria.
4. What you actually ran in this session for each step in the Steps table below, and its result. Run a
   missing check now rather than guessing its outcome.

## Title

- Start with the issue id when there is one: `ABC-123 · Add the export endpoint`.
- Otherwise a Conventional Commit style summary: `fix: keep archived users out of the nightly sync`.
- Under 72 characters, imperative, no trailing period.

## Body

Use this template and drop sections that would be empty:

```markdown
Closes #<n>            <!-- or "Part of #<n>" when work remains -->

## Summary
One or two sentences: what this pull request does and why.

## Changes
- The meaningful changes, grouped by area, as bullets

## How it was tested
- Tests added or changed; commands run
- Manual checks, with environment

## Steps
| Step | Result | Evidence |
|------|--------|----------|
| Planning | ✅ Passed | Plan agreed / acceptance criteria of #<n> |
| Development | ✅ Passed | What was built |
| Testing | ✅ Passed | The test command: 42 passed, 3 new |
| Lint and types | ✅ Passed | The linter and type checker commands |
| Security check | ✅ Passed | Secret scan, no new dependencies, `baseline-security` reviewed |
| Maintainability check | ✅ Passed | Diff reviewed for simplicity, naming, dead code |
| Documentation | ⏭️ Skipped | No user-facing change |
| CI | ❌ Failed | `build` fails on X, fixing in this pull request |

## Risks and follow-ups
- Migrations, config or secrets to set, deploy order, breaking changes
- Work left for a follow-up issue
```

## Rules

- Describe what the reviewer needs, not every file; do not paste the diff.
- The Steps table is required: every row is ✅ Passed, ❌ Failed or ⏭️ Skipped. Passed only when the step
  really ran in this work, with the command or check as evidence; Skipped always says why. Never leave out or
  soften a failed step. Update the table when a later push changes a result.
- Be explicit about anything that needs a human: secrets, roles, infrastructure, data repair.
- Never include secrets, personal data or customer data in the description.
- Keep an AI attribution line when an agent wrote the pull request.
