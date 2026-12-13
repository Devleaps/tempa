---
description: "How infrastructure changes are planned, reviewed and applied: in the pipeline, not from a laptop"
---

# Plan, review and apply

## In a CI-managed setup

- **The pipeline plans and applies; people and agents do not apply locally.** A pull request runs
  `terraform plan` for every environment it touches and posts the plan; merging (or an approved pipeline
  step) applies exactly that reviewed plan file.
- Locally you write code, run `terraform fmt`, `terraform validate` and tflint, and at most `terraform plan`
  against a non-production environment with read-only credentials, where the project allows it.
- Never `-auto-approve` outside the pipeline, never `-target` to work around a plan you do not like, and never
  `-lock=false`. The Tempa guardrails ask before every `apply` and `destroy` an agent runs and deny
  `-auto-approve`.
- Without a pipeline yet: `terraform plan -out tfplan`, review it, then `terraform apply tfplan`, with a second
  person for production.

## Reading a plan

- Read the plan resource by resource, not only the summary line. Know why each change is there.
- **Stop and ask** when a plan destroys or replaces (`-/+`) a database, a bucket with data, an identity or
  application registration, a secret store, a DNS zone or a network that others use, or touches an environment
  the change did not mean to.
- A change in a plan that the code did not make is drift: find out who changed what by hand before applying
  over it.
- "Known after apply" on an attribute that forces replacement is a replacement; check it.

## After applying

- Check that the plan after the apply is empty (no permanent diff); a diff that never goes away is a bug in the
  code or the provider.
- Change every environment the same way unless there is a stated reason not to, in the same pull request or
  the next one.
