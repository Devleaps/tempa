# Baseline

The starting point for every team, whatever the stack, and what every new tenant starts with.

## What it guards

- **Secrets in the shell** (`baseline_guardrails`, locked): credential files (`.env`, keys, SSH and cloud
  credentials, Terraform state), environment dumps, secret store reads and printed access tokens are denied.
- **Secrets in the harness's own file tools** (the default `permissions`): `Read` of the same credential files
  is denied. Templates such as `.env.example` stay readable.
- **Destructive commands** (`baseline_guardrails`, locked): sudo, disk and power commands, `rm` outside the
  workspace, piping into a shell, force pushes and deleting cloud resources are denied; discarding work,
  rewriting history, pushing to `main` and cloud changes are asked.

## MCP servers: an opt-in allowlist

Tempa's own MCP endpoints always pass Tempa's allowlist: only the endpoints the config names, and on each only
the tools its `tools` list names. MCP servers a developer adds next to Tempa stay allowed, under the harness's
own permissions: that is the product default (`allow_external_mcp: true`), and this pack does not change it.

To allow **only** the MCP endpoints in your config, set this in your `tenant.yaml` (a platform owner, in a
draft or in your config repo):

```yaml
settings:
  allow_external_mcp: { mode: locked, value: false }
```

`locked` keeps every node below the tenant from switching it back; use `open` to let a team decide for
itself. Every other MCP server's tools are then denied (`tempa/mcp-allowlist`).
