# Tempa for Codex (alpha)

[Tempa](https://tempa.devleaps.nl) brings your company's engineering standards, skills, guardrails and shared
context into every OpenAI Codex session, from one control plane. Your company configures it once; on your laptop
the plugin keeps each repo's setup in place and checks risky tool calls. Your coding traffic stays in your own
Codex plan: Tempa configures the harness, it does not proxy the model.

**Alpha.** The Codex plugin works and is released with every Tempa release, but it has had less use than the
Claude Code and GitHub Copilot plugins. Expect rough edges, and tell us what you find.

You need an account on a Tempa tenant: your company's subscription, or an installation your company runs itself.

## Install

You need the Codex CLI and Node.js 20 or newer (`node --version`). The plugin carries the `tempa` CLI, so there is
nothing else to install.

```sh
codex plugin marketplace add Devleaps/tempa-codex
codex plugin add tempa@devleaps
```

Or, in Codex, open `/plugins`, choose the Devleaps marketplace and install **Tempa**.

## Trust the hooks

Codex does not run a plugin's hooks until you trust them: run `/hooks` in Codex and trust Tempa's. Until then
Tempa's guardrails do not run. Codex may ask again after a plugin update.

## Log in

Log in once, in a terminal:

```sh
"$(ls -d ~/.codex/plugins/cache/devleaps/tempa/*/ | sort -V | tail -n 1)bin/tempa-launch" login
```

It shows a URL and a code, and your browser opens on Tempa's device page. Sign in the way your company set up:
with your work account (Microsoft, Google or GitHub), or with a sign-in link Tempa sends to your e-mail address.
Confirm the code, and you are done. Start `codex` in a repo: the session start puts the repo's profile in place,
and every tool call goes through Tempa's guardrails.

For `tempa` in your terminal, copy the wrapper once:
`install -m 755 "$(ls -d ~/.codex/plugins/cache/devleaps/tempa/*/ | sort -V | tail -n 1)scripts/tempa" ~/.local/bin/tempa`.

## What the plugin does on your machine

- **Hooks.** The plugin hooks `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop` and
  `SessionEnd`. Each runs the `tempa` CLI it carries, with Node.js, on your machine: the session start syncs your
  profile from your company's Tempa tenant, and every tool call is checked against your company's policies. The
  hooks fail closed: Codex lets a tool call run when a hook fails, so Tempa answers well inside the timeout and
  blocks the call on its own errors, also when it cannot start.
- **MCP server.** The first session writes a `tempa` MCP server into `~/.codex/config.toml`, which gives Codex
  (the CLI and the IDE extension) your company's shared context and tools from your tenant.
- **User-level hooks.** The first session also writes `~/.codex/hooks.json`, which runs `~/.tempa/codex-hook.sh`,
  so the IDE extension, which loads no plugins, is covered too. Tempa answers each event once.
- **Files in your repositories.** In a git repository, Tempa writes your profile's standards and skills into the
  repo (as `tempa-*`), and lists every path it writes in `.git/info/exclude`, so nothing reaches your commits. It
  never edits `.gitignore` or a file git tracks.
- **Your home folder.** `~/.tempa` holds your login, the cached profiles and the launcher's path.

More in the documentation: https://tempa.devleaps.nl/docs/install#codex

## Updates

Each Tempa release updates this repository:

```sh
codex plugin marketplace upgrade devleaps
codex plugin add tempa@devleaps
```

Then trust the changed hooks again in `/hooks` if Codex asks.

## More

- Something wrong? Run `tempa doctor`: every failed check comes with a one-line fix.
- The full guide, with locking Codex down for an organisation: https://tempa.devleaps.nl/docs/install#codex
- Remove Tempa, while the plugin is still there: `tempa clean --all` takes back what Tempa wrote into your
  repositories (files you changed are kept and listed; `--dry-run` shows what it would do), then `tempa logout`
  (without the wrapper: `"$(ls -d ~/.codex/plugins/cache/devleaps/tempa/*/ | sort -V | tail -n 1)bin/tempa-launch" logout`).
  Then remove the plugin in `/plugins`, delete `~/.tempa`, and take Tempa's hooks out of `~/.codex/hooks.json` and
  `[mcp_servers.tempa]` out of `~/.codex/config.toml`.

## Support, security and licence

- Questions and support: https://tempa.devleaps.nl/contact, or your company's Tempa administrator.
- Found a vulnerability? See [SECURITY.md](SECURITY.md); please do not open a public issue.
- The plugin and the CLI are open source under the European Union Public Licence 1.2 (EUPL-1.2), like the rest of
  Tempa's core. See [LICENSE](LICENSE). The Tempa name and logo are trademarks of Devleaps and not part of it.
- The CLI contains open source components under their own licences: see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This repository is release output, built from Tempa's own source on every release. Pull requests and issues are
not accepted here.
