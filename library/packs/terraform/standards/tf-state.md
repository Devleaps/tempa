---
description: Remote state, locking and keeping secrets out of state's reach
---

# Terraform state

- **Remote state only**, in a backend with locking (an object store with locking, or the platform's managed
  backend), encrypted at rest, with versioning so an earlier state can be restored. Never a local
  `terraform.tfstate` for shared infrastructure, and never state committed to Git.
- One state per environment and stack, small enough that a plan stays readable and a mistake stays
  contained. Production state lives in its own backend or prefix with its own access.
- **State holds secrets in plain text** (passwords, keys, outputs). Access to the backend is as sensitive as
  the secrets themselves: only the pipeline and a few people may read it. Do not print state (`state pull`,
  `show -json`, `output -json`) into logs or an agent's context.
- Locks protect concurrent runs; `force-unlock` only after making sure the run holding the lock is dead.
- State changes go through code (`moved`, `import`, `removed` blocks) so they show in a reviewed plan.
  `terraform state rm`, `mv` and `push` are a last resort, done by a person, with a backup of the state first.
- Workspaces are not environments with different access; use separate states for those.
- Read values from other stacks through `terraform_remote_state` or, better, data sources and outputs
  published on purpose; never by reading another stack's state file.
