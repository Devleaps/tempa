---
description: Branches, commits and pull requests for people and coding agents
---

# Git and pull requests

## Branches

- Never commit to `main`. Every change goes through a branch and a pull request, so `main` is always
  releasable.
- Branch names: `<issue-id>-<short-slug>` (for example `ABC-123-profile-resolver`), or `<type>/<slug>` where
  there is no issue.
- After a squash merge the branch is done. Rebase stacked work with
  `git rebase --onto origin/main <old-branch-tip>` instead of pushing more commits to it.
- Checkouts can be shared between sessions and agents: check `git status` before every change and stage
  explicit paths (`git add path/to/file`), never everything at once.

## Commits

Conventional Commits, imperative and lowercase:

```text
<type>(<scope>): <subject under 72 characters>

Why the change was needed, in a short paragraph.

- What changed, as bullets

Co-Authored-By: <model> <noreply@example.com>
```

- Types: `feat`, `fix`, `refactor`, `chore`, `docs`, `test`; `!` after the type for a breaking change.
- No vague subjects ("fix bug", "update code"), no past tense, no trailing period.
- Add a `Co-Authored-By` trailer when an AI agent wrote part of the change.
- Never commit secrets, `.env` files or build output (generated code that CI checks for drift is the
  exception). Never skip the commit hooks (`--no-verify`): they are often the secret scan.

## Pull requests

- One topic per pull request, small enough to review in one sitting.
- The title starts with the issue id when there is one.
- Body: what and why, how it was tested, what could not be verified, risks and follow-ups. Link the issue
  (`Closes #n` only when the pull request really finishes it). The `baseline-pr-description` skill writes it.
- An agent lists the steps it followed with the outcome of each: planning, development, testing, lint and
  types, security check, maintainability check, documentation and CI. A step is only passed when it actually
  ran; a failed or skipped step stays in the list with the reason.
- CI is green before review. Do not merge without the required approvals; never force-push to a branch
  someone else is reviewing.
- When a change spans services, ship the provider before the caller, so a newer caller degrades instead of
  breaking. Keep a deprecated alias until every caller has moved.

## Working with an AI agent

- Agree the plan first for anything larger than a small fix, and work in phases you can review.
- An agent commits, pushes, merges or deploys only when asked to. Merging a deployment repo is a production
  change.
- Read the agent's diff like a colleague's: you own what you merge.
