---
name: tempa-login
description: Log this device in to Tempa, Devleaps' control plane for standards, guardrails and shared context. Use when Tempa says it is not logged in, or when the developer asks to set up or log in to Tempa.
---

# Log in to Tempa

Tempa needs one login per device. It shows a URL and a code; the developer confirms the code in a browser.

1. Ask the developer to run this in a terminal (not through your shell tool: it opens a browser and waits for them):

   ```sh
   node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs login
   ```

   On Windows, in PowerShell: `node "$HOME\.gemini\config\plugins\tempa\bin\tempa-launch.mjs" login`. With the
   `tempa` CLI on their PATH, `tempa login` does the same.

2. When they are done, ask them to start a new Antigravity conversation in a repository. Tempa's first message says
   which profile applies.

If something does not work, `tempa doctor` lists every problem with a one-line fix.
