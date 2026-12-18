# Tempa for Gemini CLI (alpha)

[Tempa](https://tempa.devleaps.nl) brings your company's engineering standards, skills, guardrails and shared
context into every Gemini CLI session, from one control plane. Your company configures it once; on your laptop the
extension keeps each repo's setup in place and checks risky tool calls. Your coding traffic stays in your own
Gemini plan: Tempa configures the harness, it does not proxy the model.

**Alpha.** The Gemini CLI extension works and is released with every Tempa release, but it has had less use than
the Claude Code and GitHub Copilot plugins. Expect rough edges, and tell us what you find.

You need an account on a Tempa tenant: your company's subscription, or an installation your company runs itself.

## Install

You need the Gemini CLI and Node.js 20 or newer (`node --version`). The extension carries the `tempa` CLI, so
there is nothing else to install.

```sh
gemini extensions install https://github.com/Devleaps/tempa-gemini-cli --consent
```

Add `--auto-update` to have Gemini update the extension itself. The extension's hooks run once it is installed:
Gemini asks for no trust step.

## Log in

Log in once, in a terminal:

```sh
node ~/.gemini/extensions/tempa/bin/tempa-launch.mjs login
```

It shows a URL and a code, and your browser opens on Tempa's device page. Sign in the way your company set up:
with your work account (Microsoft, Google or GitHub), or with a sign-in link Tempa sends to your e-mail address.
Confirm the code, and you are done. Start `gemini` in a repo: the session start puts the repo's profile in place,
and every tool call goes through Tempa's guardrails.

## What the extension does on your machine

- **Hooks.** The extension hooks `SessionStart`, `BeforeAgent`, `BeforeTool`, `AfterTool`, `AfterAgent` and
  `SessionEnd`. Each runs the `tempa` CLI it carries, with Node.js, on your machine: the session start syncs your
  profile from your company's Tempa tenant, and every tool call is checked against your company's policies. The
  hooks fail closed: Gemini lets a tool call run when a hook times out or fails, so Tempa answers well inside the
  timeout and denies the call on its own errors, also when it cannot start.
- **MCP server.** The extension adds a `tempa` MCP server (the same CLI), which gives Gemini your company's shared
  context and tools from your tenant.
- **Files in your repositories.** In a git repository, Tempa writes your profile's standards, skills, commands and
  agents into the repo (as `tempa-*`), and lists every path it writes in `.git/info/exclude`, so nothing reaches
  your commits. It never edits `.gitignore` or a file git tracks.
- **Your home folder.** `~/.tempa` holds your login, the cached profiles and the launcher's path.

More in the documentation: https://tempa.devleaps.nl/docs/install#gemini-cli

## Updates

Each Tempa release updates this repository:

```sh
gemini extensions update tempa
```

## More

- Something wrong? Run `tempa doctor`: every failed check comes with a one-line fix.
- The full guide, with locking Gemini CLI down for an organisation: https://tempa.devleaps.nl/docs/install#gemini-cli
- Switch Tempa off for a while: `gemini extensions disable tempa`.
- Remove Tempa, while the extension is still there: `tempa clean --all` takes back what Tempa wrote into your
  repositories (files you changed are kept and listed; `--dry-run` shows what it would do), then `tempa logout`
  (without the wrapper: `node ~/.gemini/extensions/tempa/bin/tempa-launch.mjs logout`). Then
  `gemini extensions uninstall tempa` and delete `~/.tempa`.

## Support, security and licence

- Questions and support: https://tempa.devleaps.nl/contact, or your company's Tempa administrator.
- Found a vulnerability? See [SECURITY.md](SECURITY.md); please do not open a public issue.
- The extension and the CLI are open source under the European Union Public Licence 1.2 (EUPL-1.2), like the rest
  of Tempa's core. See [LICENSE](LICENSE). The Tempa name and logo are trademarks of Devleaps and not part of it.
- The CLI contains open source components under their own licences: see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This repository is release output, built from Tempa's own source on every release. Pull requests and issues are
not accepted here.
