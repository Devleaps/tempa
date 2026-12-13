---
name: login
description: Log this device in to Tempa, Devleaps' control plane for standards, guardrails and shared context. Use when Tempa says it is not logged in, or when the developer asks to set up or log in to Tempa.
---

# Log in to Tempa

Tempa needs one login per device. It shows a URL and a code; the developer confirms the code in a browser.

1. Ask the developer to run this in a terminal (not in your sandbox: it opens a browser and waits for them):

   ```sh
   "$(ls -d ~/.codex/plugins/cache/devleaps/tempa/*/ | sort -V | tail -n 1)bin/tempa-launch" login
   ```

   With the `tempa` CLI on their PATH, `tempa login` does the same.

2. When they are done, ask them to start a new Codex session in a repository. Tempa's first message says which
   profile applies.

For the `tempa` command in their terminal, they can copy the plugin's wrapper once:

```sh
install -m 755 "$(ls -d ~/.codex/plugins/cache/devleaps/tempa/*/ | sort -V | tail -n 1)scripts/tempa" ~/.local/bin/tempa
```

If something does not work, `tempa doctor` lists every problem with a one-line fix.
