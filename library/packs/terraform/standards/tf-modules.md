---
description: Structuring Terraform and OpenTofu code in modules and environments
---

# Terraform modules and layout

## Layout

- Root modules per environment or stack (`envs/dev`, `envs/prod`, or one root per stack with a
  `.tfvars` per environment); reusable modules in `modules/<name>`. A root module holds wiring and values, not
  resource logic.
- Every module has `main.tf`, `variables.tf`, `outputs.tf` and `versions.tf`, and a short `README.md`
  (terraform-docs can generate the inputs and outputs).
- Most changes are data: a new entry in a map variable, not new HCL. Prefer `for_each` over a map with stable
  keys to `count` (removing an item from a list renumbers everything after it).

## Versions

- Pin `required_version` and every provider in `required_providers` with `~>`, and commit
  `.terraform.lock.hcl` (with hashes for the platforms CI and developers use).
- Pin module sources to a tag or commit, never a branch.

## Variables and outputs

- Every variable has a `type` and a `description`; `validation` blocks for values with rules. Defaults only
  where one value is right for every environment.
- Secrets never go in `.tf`, `.tfvars` or defaults: mark them `sensitive = true` and read them from a secret
  store or the pipeline's environment. A secret store is created empty by code and filled outside it.
- Outputs carry what callers need, marked `sensitive` where they hold a secret.

## Code

- `terraform fmt` and `terraform validate` are clean; tflint (with the provider's ruleset) where the project
  runs it; Trivy or Checkov for misconfigurations.
- Names: `snake_case`, resources named for their role (`aws_s3_bucket.logs`), not repeating the type.
- Refactor with `moved` blocks, adopt existing resources with `import` blocks and drop them with `removed`
  blocks, all in code and reviewed in the plan, instead of `terraform state` commands.
- Protect what must not be replaced by accident (databases, buckets with data, identities, DNS zones) with
  `lifecycle { prevent_destroy = true }`.
- Tag every resource that supports it with owner, environment and cost centre through provider
  `default_tags` or a shared locals map.
