# When Tempa says no

What a deny or an ask from Tempa means, why it happened, and what you can do next: read the reason, ask for an
exception when the call was legitimate, or ask the people who set the rules.

## What you see

Tempa's hook checks a tool call before your coding agent runs it. When a policy objects, the harness shows a
message like this:

```text
Tempa (python_uv): Use uv instead of pip.
Blocks legitimate work? Ask for an exception at https://tempa.example.com/me/decisions (the Tempa admins of team-platform decide).
```

- **The first line** names the policies that decided (in brackets) and their reason.
- **The second line**, under a deny or ask from your organisation's policies, is your next step. The link goes to **My decisions** on your organisation's own Tempa web
  app: the CLI takes its address from the control plane you logged in to, so it is never a hard-coded host. It
  names the node of your profile, whose admins decide. When the CLI does not know the web app yet (it learns it
  at login and sync), the line names who to ask without a link. For a rule no exception can waive, it names who
  to ask and links to this page.
- **Guidance**, when the policy has any, goes to the agent as extra context, so it can try another way (for
  example `uv add` instead of `pip install`).

The message is the same in every harness Tempa supports: Claude Code, Codex, GitHub Copilot, Gemini CLI and
Antigravity. Only where it appears differs (a permission prompt, a tool error the agent reads, a system
message). See [Hooks per harness](hooks.md).

## Deny and ask

- **Deny**: the call does not run. The agent sees the reason and usually picks another way.
- **Ask**: the harness asks you to confirm the call. Where it cannot ask from a hook (Codex, Gemini CLI before
  0.36, Antigravity in a session nobody can answer), Tempa turns the ask into a deny whose reason says how to go on: the
  agent explains what it wants to run and why, and if you agree you run it yourself, or a policy owner allows it
  in Tempa.

Some denies come from Tempa itself, not from your organisation's policies:

| Rule | Why |
|------|-----|
| `tempa/own-files` | Tempa's own folder (`~/.tempa`, with your login tokens) is off limits to the agent. |
| `tempa/mcp-allowlist` | The MCP server, endpoint or tool is not in your profile for this repo. |
| `tempa/account-policy` | Your organisation allows other kinds of Claude account than the one in use. |
| `tempa/offline`, `tempa/no-profile` | Tempa could not reach the control plane and followed the cached profile's offline rules, or has no profile yet. `tempa doctor` says why. |

## Ask for an exception

When a policy blocks legitimate work, open **Me › My decisions** in the Tempa web app (the link in the message).
It lists your own denies and asks of the last 30 days, with the tool, the rule and why, and the reason the harness
showed where the log kept it (see [What Tempa keeps](#what-tempa-keeps)).
Only you see your decisions.

**Ask for an exception** takes your reason and, optionally, the command to allow. Never put a secret in either.
An exception can waive a policy bundle or the profile's default decision. The rules Tempa enforces itself (the
table above) cannot be waived; the page says so.

Who decides: the people who may approve config on your node, its node admins and the team leads and platform
owners above it. They turn your request into a config change, which then goes through the normal review, or
decline it with a reason. You see the status on the same page and can withdraw an open request. Details:
[Policies](policies.md#asking-for-an-exception).

Do not work around a deny (for example by running the command another way so the policy does not see it). If a
rule is wrong, an exception or a change to the config is the way to fix it for everyone.

## What Tempa keeps

The decision log behind My decisions keeps the tool, the decision, the policies, your node, the harness and the
session, under a pseudonym. It never keeps the command itself. An exception request keeps the command only when
you type it in.

A policy's reason can contain words from the command, so the log keeps it only where your team turned on tool
details for the repo (`log_tool_details`), and then in its own words only: the CLI replaces paths, URLs, e-mail
addresses and quoted values with `…`, and keeps no reason at all when it looks like it holds a secret. Elsewhere My
decisions explains the decision in words from the policy names alone.
