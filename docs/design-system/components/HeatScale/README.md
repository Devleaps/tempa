# HeatScale

The five policy verdicts as a vertical temperature scale, hottest at the top, with a gradient bar alongside.

- Markup: `.tp-heat` > `.tp-heat__bar` (decorative, `aria-hidden="true"`) and `.tp-heat__list` of `.tp-heat__item`, each with a `tp-title tp-v-*` verdict word and one sentence.
- Order never changes: deny, ask, guidance, allow, defer. Headline it with the rule it illustrates: the hottest verdict wins.
- The bar is the only other gradient in the system besides the glow; it is built entirely from verdict tokens, so it follows the theme.
