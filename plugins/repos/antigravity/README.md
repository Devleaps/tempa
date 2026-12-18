# Tempa for Antigravity (alpha)

[Tempa](https://tempa.devleaps.nl) brings your company's engineering standards, skills, guardrails and shared
context into Google Antigravity (the `agy` CLI, the App and the IDE), from one control plane. Your company
configures it once; on your laptop the plugin keeps each repo's setup in place and checks risky tool calls. Your
coding traffic stays in your own plan: Tempa configures the harness, it does not proxy the model.

**Alpha.** The Antigravity plugin works and is released with every Tempa release, but it has had less use than the
Claude Code and GitHub Copilot plugins. Expect rough edges, and tell us what you find.

You need an account on a Tempa tenant: your company's subscription, or an installation your company runs itself.

## Install

You need Node.js 20 or newer (`node --version`). The plugin carries the `tempa` CLI, so there is nothing else to
install. One plugin serves the CLI, the App and the IDE: all three read `~/.gemini/config/plugins/`.

```sh
agy plugin install https://github.com/Devleaps/tempa-antigravity
```

Without `agy` (the App or the IDE alone), clone this repository into the plugins folder and restart the App or the
IDE:

```sh
git clone --depth 1 https://github.com/Devleaps/tempa-antigravity.git ~/.gemini/config/plugins/tempa
```

Do not use `agy plugin import gemini` for Tempa: it copies the Gemini extension without its hooks, so Tempa's
guardrails would be missing.

## Log in

Log in once, in a terminal:

```sh
node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs login
```

It shows a URL and a code, and your browser opens on Tempa's device page. Sign in the way your company set up:
with your work account (Microsoft, Google or GitHub), or with a sign-in link Tempa sends to your e-mail address.
Confirm the code, and you are done. Start a conversation in a repo: the session start puts the repo's profile in
place, and every tool call goes through Tempa's guardrails.

## What the plugin does on your machine

- **Hooks.** The plugin hooks `SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`, `PostInvocation` and
  `Stop`. Each runs the `tempa` CLI it carries, with Node.js, on your machine: the session start syncs your profile
  from your company's Tempa tenant, and every tool call is checked against your company's policies. The hooks
  fail closed: when Tempa cannot start, the launcher denies the call with the fix instead of letting it run
  unchecked.
- **MCP server.** The plugin adds Tempa's MCP server (`tempa_tempa`), which gives Antigravity your company's shared
  context and tools from your tenant.
- **Files in your repositories.** At the start of every session Tempa writes your profile's standards, skills,
  commands (as skills) and agents into the repo's `.agents/` folder (as `tempa-*`), and lists every path it writes
  in `.git/info/exclude`, so nothing reaches your commits. It never edits `.gitignore` or a file git tracks.
- **Telemetry.** Antigravity exports none, so Tempa's hook reports sessions, prompts (counted, never their text),
  model calls and tool calls to your company's Tempa tenant. Antigravity's own **Enable Telemetry** setting is
  separate: it sends your interactions to Google.
- **Your home folder.** `~/.tempa` holds your login, the cached profiles and the launcher's path.

More in the documentation: https://tempa.devleaps.nl/docs/install#antigravity

## Updates

Each Tempa release updates this repository. Install again with the same command; it replaces the plugin folder:

```sh
agy plugin install https://github.com/Devleaps/tempa-antigravity
```

## More

- Something wrong? Run `tempa doctor`: every failed check comes with a one-line fix.
- The App and the IDE: `tempa setup --yes --harness antigravity` also adds Tempa's user-level hooks, which every
  Antigravity surface runs.
- The full guide, with locking Antigravity down for an organisation:
  https://tempa.devleaps.nl/docs/install#antigravity
- Remove Tempa, while the plugin is still there: `tempa clean --all` takes back what Tempa wrote into your
  repositories (files you changed are kept and listed; `--dry-run` shows what it would do), then `tempa logout`
  (without the wrapper: `node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs logout`). Then
  `agy plugin uninstall tempa` and delete `~/.tempa`.

## Support, security and licence

- Questions and support: https://tempa.devleaps.nl/contact, or your company's Tempa administrator.
- Found a vulnerability? See [SECURITY.md](SECURITY.md); please do not open a public issue.
- The plugin and the CLI are open source under the European Union Public Licence 1.2 (EUPL-1.2), like the rest of
  Tempa's core. See [LICENSE](LICENSE). The Tempa name and logo are trademarks of Devleaps and not part of it.
- The CLI contains open source components under their own licences: see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This repository is release output, built from Tempa's own source on every release. Pull requests and issues are
not accepted here.
