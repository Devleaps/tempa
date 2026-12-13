# NavBar

The floating pill navigation of the website: mark and TEMPA wordmark on the left, section links and one primary button on the right.

- Markup: `<header>` holding `<div class="tp-nav">` with `<a class="tp-nav__brand">` (inline SVG mark with `class="tp-mark"` plus the word TEMPA) and `<nav class="tp-nav__links">`.
- Sticky at the top with 14px of space above it, max 1240px wide. On scroll it may get a translucent `surface` with backdrop blur.
- Four section links at most, then one `tp-btn tp-btn--primary tp-btn--sm`. The links wrap below the brand on phones.
- The control plane uses a sidebar instead, with the same mark, `surface-selected` for the active item and a 3px inset accent edge.
