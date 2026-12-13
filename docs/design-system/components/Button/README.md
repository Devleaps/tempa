# Button

Pill-shaped action in two variants: primary (accent fill) for the one main action, ghost (outline) for everything else.

- Classes: `tp-btn` plus `tp-btn--primary` or `tp-btn--ghost`; add `tp-btn--sm` in dense UI (40px tall). Default height is 48px.
- One primary button per view area. On an accent background (none in this system), do not use a primary button.
- Text on primary is `on-accent`, never white. Labels are verbs in sentence case: "Join the pilot", "Open the control plane".
- Use a real `<button>` for actions and `<a class="tp-btn">` for navigation. Disabled uses the `disabled` attribute.
- Hover lifts 1px and lightens primary to `accent-hover`; focus shows the `focus` ring.
