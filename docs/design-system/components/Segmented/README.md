# Segmented

A pill-shaped toggle group for switching a view: "Without Tempa / With Tempa", a period picker (7d, 28d, 90d), or harness tabs.

- Markup: `<div class="tp-seg" role="group" aria-label="…">` with `<button aria-pressed="true|false">` children. Add `tp-seg--mono` for short codes such as periods.
- The selected button gets the accent fill with `on-accent` text. Exactly one is pressed.
- Two to four options. For more, use a select or tabs.
- The consumer provides the state handling; the component is styling only.
