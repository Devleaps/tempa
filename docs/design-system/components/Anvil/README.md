# Anvil

The signature console: a list of agent actions beside a stage that stamps the policy verdict in huge type, with the forge glow behind it.

- Markup: `.tp-anvil` > `.tp-anvil__head` (two mono labels) and `.tp-anvil__body` > `.tp-anvil__list` of `button.tp-row` (each with `.tp-row__tool` and `.tp-row__cmd`) and `.tp-anvil__stage`.
- The stage holds the command (`tp-meta`), the stamp (`tp-verdict tp-v-*`), one sentence explaining why, and chips for the policy, bundle and audit.
- Set `--row-verdict` on the pressed row to the verdict's token so its border and tool label match the stamp, for example `style="--row-verdict: var(--verdict-deny)"`. The stage glow uses the theme's `glow` token.
- Use it once per page, as the hero demo or the product explainer. The consumer provides the selection logic.
- Example commands are realistic and safe (`pip install requests`, `git push --force origin main`, `uv run pytest -q`).
