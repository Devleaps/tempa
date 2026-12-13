# Spike: Node availability and install flow (TEMPA-003)

Status: done · Date: 2026-10-17 · Story: [TEMPA-003](../backlog/stories/TEMPA-003-spike-node-availability-and-install-flow.md)

## Question

The Tempa client (`tempa` CLI, tech spec §3.1) is a Node 20+ program, and the Claude Code plugin runs it from
hooks. Can we count on every Devleaps developer having Node 20+ on PATH, now that Claude Code itself installs
without Node? If not, do we keep Node and check for it, or plan a compiled binary?

## Answer in short

- **Claude Code no longer needs Node at all.** The recommended native installer puts a self-contained binary in
  `~/.local/share/claude/versions/<version>` with a launcher symlink at `~/.local/bin/claude`. Even the npm
  package now only delivers that same native binary; the installed `claude` does not invoke Node. So "has Claude
  Code" says nothing about "has Node".
- Tested on macOS (this machine) and Linux (Debian 12 and Alpine 3.22 containers): the native installer works on a
  machine with no Node, and `claude --version` runs with no Node on PATH.
- On this machine Node 22 is present, but **only through nvm**. With a minimal PATH (what an IDE- or
  desktop-launched process can see) there is no `node`. A hook written as `node …` would then fail to start.
- **Recommendation: keep Node for the MVP**, but never call `node` directly from a hook. The plugin calls a small
  POSIX `sh` launcher that finds a suitable Node and fails in a defined, visible way when it can't. `tempa doctor`
  and a SessionStart check report the problem. Keep the client a single runtime-neutral bundle, so a compiled
  binary (`bun build --compile`) stays a build-step change if the team results or the pilot call for it.
- **The team share is still unknown.** Collect it with [`check-node.sh`](check-node.sh) (see
  [Collect results from the team](#collect-results-from-the-team)).

## How Claude Code installs today (official docs)

Source: [Advanced setup](https://code.claude.com/docs/en/setup), fetched 2026-10-17.

| Method                    | Command                                                                                                                                                                                      | Needs Node?                                                                            | Auto-update                                    |
| ------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------- | ---------------------------------------------- |
| Native (recommended)      | `curl -fsSL https://claude.ai/install.sh \| bash`                                                                                                                                            | No                                                                                     | Yes, in the background                         |
| Homebrew                  | `brew install --cask claude-code` (stable) or `claude-code@latest`                                                                                                                           | No                                                                                     | No (opt in with `CLAUDE_CODE_PACKAGE_MANAGER_AUTO_UPDATE=1`) |
| apt / dnf / apk           | signed repos at `downloads.claude.ai/claude-code/...`                                                                                                                                        | No                                                                                     | No                                             |
| npm                       | `npm install -g @anthropic-ai/claude-code`                                                                                                                                                   | Only to run the install (Node 22+). "The installed `claude` binary does not itself invoke Node." | Yes, if the npm prefix is writable             |

Further facts from the docs that matter for Tempa:

- On macOS and Linux the native installer "manages the launcher at `~/.local/bin/claude` as a symlink into
  `~/.local/share/claude/versions/`". Old versions are cleaned up automatically (keeps the two newest).
- The npm package "installs the same native binary as the standalone installer", through a per-platform optional
  dependency such as `@anthropic-ai/claude-code-darwin-arm64`.
- Supported platforms: macOS 13+, Ubuntu 20.04+, Debian 10+, Alpine 3.19+ (needs `libgcc`, `libstdc++`,
  `ripgrep`), Windows 10 1809+ (native or WSL), x64 and arm64.
- The macOS binary is signed by "Anthropic PBC" and notarized. Releases publish a GPG-signed `manifest.json` with
  SHA256 checksums.
- Admins can pin versions with managed settings (`minimumVersion`, `requiredMinimumVersion`,
  `requiredMaximumVersion`) and choose the release channel with `autoUpdatesChannel`.
- `claude doctor` prints read-only install and settings diagnostics.
- The older `~/.claude/local` layout came from the previous npm-based "local" installer. The check script still
  detects it, but the current setup page doesn't describe it.

Observation: Anthropic itself ships Claude Code as a Bun-compiled single executable. The Linux arm64 binary of
2.1.302 is 285 MB and contains Bun runtime strings (`oven-sh/bun`). That is the same route as option B below,
and it shows the size cost.

## What we tested

### macOS (this machine, arm64, Claude Code 2.1.302, Node 22 via nvm)

`sh docs/spikes/check-node.sh`, also run under `dash` to confirm it is POSIX (the cmux wrapper path is shortened):

```text
tempa-check-node v1
summary: node=v22.9.0 node>=20=yes node_source=nvm claude_install=native os=Darwin/arm64
---
os:                 Darwin 27.0.1 arm64
node path:          ~/.nvm/versions/node/v22.9.0/bin/node
node version:       v22.9.0
node >= 20:         yes
node source:        nvm
node, minimal PATH: not found
claude path:        <TMPDIR>/cmux-cli-shims/<id>/claude
claude resolves to: ~/.local/share/claude/versions/2.1.302
claude version:     2.1.302 (Claude Code)
claude install:     native (behind a wrapper)
claude on PATH:     <TMPDIR>/cmux-cli-shims/<id>/claude=other ~/.local/bin/claude=native
native launcher:    yes (~/.local/bin/claude, ~/.local/share/claude/versions)
legacy local:       no (~/.claude/local)
npm global package: no (@anthropic-ai/claude-code)
```

The native binary runs with Node off the PATH:

```text
$ env PATH=/usr/bin:/bin ~/.local/bin/claude --version
2.1.302 (Claude Code)
$ otool -L ~/.local/bin/claude      # only system libraries, no libnode
	/usr/lib/libicucore.A.dylib
	/usr/lib/libresolv.9.dylib
	/usr/lib/libc++.1.dylib
	/usr/lib/libSystem.B.dylib
$ env PATH=/usr/bin:/bin sh -c 'command -v node || echo "no node on minimal PATH"'
no node on minimal PATH
```

Two findings came out of this run:

1. The first `claude` on PATH can be a wrapper. Here a terminal multiplexer (cmux) puts a shim in front. IDEs and
   corporate launchers do the same. The script walks the whole PATH to find the real install.
2. Node is there for the interactive shell only. Anything started without the nvm shell init cannot find it.

### Linux (Podman containers, arm64, no Node installed)

Install as a normal user with the documented command, then run the check:

```text
== distro: Debian GNU/Linux 12 (bookworm) (aarch64)
== node before install: none
✅ Installation complete!
2.1.302 (Claude Code)
/home/dev/.local/bin/claude -> /home/dev/.local/share/claude/versions/2.1.302
/home/dev/.local/bin/claude: ELF 64-bit LSB executable, ARM aarch64, dynamically linked, interpreter /lib/ld-linux-aarch64.so.1
node now: none
summary: node=none node>=20=no node_source=none claude_install=native os=Linux/aarch64
```

```text
== distro: Alpine Linux v3.22 (aarch64)          # with bash curl libgcc libstdc++ ripgrep, as documented
== node before install: none
2.1.302 (Claude Code)
/home/dev/.local/bin/claude: ELF 64-bit LSB executable, ARM aarch64, dynamically linked, interpreter /lib/ld-musl-aarch64.so.1
node now: none
summary: node=none node>=20=no node_source=none claude_install=native os=Linux/aarch64
```

The installer warns when `~/.local/bin` is not on PATH ("Native installation exists but ~/.local/bin is not in
your PATH"). That is the only manual step.

npm install (in `node:22-bookworm-slim`) for comparison. Note that the resolved target is a native `claude.exe`,
not a JS file:

```text
summary: node=v22.22.3 node>=20=yes node_source=system claude_install=npm-global os=Linux/aarch64
claude resolves to: /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe
```

Not tested: Windows (out of scope for the MVP pilot) and x86_64 hardware. The installer and binaries are the
same per platform, so we expect no difference.

## What this means for a Node-based client

How hooks start matters more than whether Node exists:

- A plugin hook in shell form runs through `sh -c` with Claude Code's own environment
  ([hooks reference](https://code.claude.com/docs/en/hooks#exec-form-and-shell-form)). When Claude Code starts from
  a terminal, PATH has whatever the shell profile added, including nvm. When it starts from the VS Code or
  JetBrains extension, or the desktop app, PATH may not include nvm, fnm, asdf or mise shims.
- If `node` can't start, the hook "can't start", which is a non-blocking error by default. With
  `onFailure: "block"` (see the [TEMPA-004 spike](claude-code-hooks-otel.md)) every guarded tool call is blocked.
  Our fail-closed choice therefore turns a missing Node into a session that can't run tools. That is safe, but
  the developer needs a clear message, not `node: not found`.
- Version managers change the active Node per directory (`.nvmrc`, `.tool-versions`). A project pinned to Node 18
  would run our hook on Node 18 if we resolve `node` from PATH inside that project.

## Options

### A. Keep Node 20+ (tech spec as written)

Ship `client/dist/tempa.js` as one bundled ESM file, installed with npm or vendored in the plugin, and run it with
the developer's Node.

- Pros: small artifact (about 1 MB), one build, fast iteration, no code signing, easy to debug. Matches TEMPA-001
  and the rest of the backlog.
- Cons: depends on something Claude Code no longer brings. The PATH and version-manager issues above. Needs a
  clear story for developers without Node.

### B. Compiled single binary

`bun build --compile --target=bun-darwin-arm64|bun-darwin-x64|bun-linux-x64|bun-linux-arm64|…-musl` from the same
TypeScript, or Node's single executable applications (SEA, `node --experimental-sea-config` plus `postject`).

- Pros: no runtime dependency. Same model as Claude Code itself. Immune to `.nvmrc` and version managers.
- Cons: about 60 to 100 MB per platform for Bun (Claude Code's own binary is 285 MB). A per-platform CI matrix. On
  macOS the binary must be signed and notarized, or Gatekeeper and MDM policies block it when it arrives through
  a browser or managed download. SEA injection breaks the existing signature, so it needs re-signing. We need our own update channel and checksum manifest. Bun's Node
  compatibility is good but not complete, so every dependency has to be tested on Bun.

## Recommendation

**Keep Node 20+ for the MVP (option A), with three safeguards. Plan option B only if the team results or the
pilot show it is needed.**

1. **Launcher, not `node` in hooks.** The plugin's hooks call `"${CLAUDE_PLUGIN_ROOT}"/bin/tempa-launch`, a
   POSIX `sh` script that:
   - picks a Node in this order: `TEMPA_NODE` (set by `tempa login`/`doctor` to the absolute path that worked),
     `node` on PATH, then the well-known locations (`~/.nvm/versions/node/*`, `~/.volta/bin`,
     `~/.local/share/fnm`, `/opt/homebrew/bin`, `/usr/local/bin`)
   - checks the major version is 20 or higher
   - on success, runs `exec "$node" "${CLAUDE_PLUGIN_ROOT}/dist/tempa.js" "$@"`
   - on failure, prints the event-correct JSON itself: a PreToolUse `deny` with the reason "Tempa needs Node 20+:
     run `tempa doctor`", a SessionStart `additionalContext` and `systemMessage` warning. This is defined
     fail-closed behaviour instead of a raw "can't start".
   Storing the absolute path in `TEMPA_NODE` also stops a project's `.nvmrc` from switching our runtime.
2. **`tempa doctor` (TEMPA-021)** already checks the Node version and PATH. It should also run the same discovery
   as the launcher, with a minimal PATH, and report the result.
3. **SessionStart check.** The SessionStart hook reports a missing or old Node to the developer through
   `systemMessage`. Whether Tempa is healthy is then visible at the start of every session, not at the first
   blocked tool call.

Keep option B cheap. Bundle the client with no native addons and no reliance on `node:` APIs that Bun lacks, and
add a CI job that runs `bun build --compile` on the bundle and runs the test suite against the binary. Switching
later is then a packaging change.

Switch to option B if **either** of these holds:

- fewer than about 90% of developers report `node>=20=yes` with the check script, or many report `node_source`
  as a version manager while they mainly use Claude Code from an IDE
- the pilot (TEMPA-030) shows hook failures caused by Node not being found or being the wrong version

These items are for TEMPA-019 (plugin: launcher), TEMPA-021 (doctor: discovery and minimal-PATH check) and
TEMPA-018 (SessionStart warning). They fit inside those stories, so no new story is added.

## Collect results from the team

We can't survey developers from this spike. The script makes collecting results a two-minute job:

1. Post in the Devleaps engineering Slack channel (a thread per run):
   > Tempa check, takes 5 seconds and changes nothing. Run
   > `gh api repos/Devleaps/tempa/contents/docs/spikes/check-node.sh -H "Accept: application/vnd.github.raw" | sh`
   > (the repo is private, so plain `curl` on the raw URL won't work; `sh docs/spikes/check-node.sh` from a
   > checkout also works). Paste the output in this thread, and say whether you mostly use Claude Code from the
   > terminal, an IDE or the desktop app.
2. The script prints paths under `$HOME` as `~`, so the output doesn't show user names. It makes no network
   calls and writes nothing.
3. Tally the `summary:` lines. Each line is `key=value` pairs, so they paste straight into a sheet. Count
   `node>=20=yes`, `node_source` and `claude_install`.
4. Record the share and the decision under "Results" below, and mention it in TEMPA-019.

### Results

_Pending: needs the script run by the team. Fill in: date, number of developers, share with `node>=20=yes`,
share on a version manager, share using an IDE or the desktop app, decision._

## Sources

- Claude Code, [Advanced setup](https://code.claude.com/docs/en/setup): install methods, npm note "does not itself
  invoke Node", launcher layout, platform requirements, signing.
- Claude Code, [Hooks reference](https://code.claude.com/docs/en/hooks): exec and shell form, non-blocking error
  on "can't start", `onFailure`.
- Local runs on 2026-10-17: macOS 27.0.1 arm64, Debian 12 and Alpine 3.22 arm64 containers (Podman), Claude Code
  2.1.302.
