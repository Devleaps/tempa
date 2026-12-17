# Field

A labelled text input for forms that sit on a light surface: the pilot form card or a plate section.

- Markup: `<div class="tp-field">` with `<label class="tp-label" for>`, `<input class="tp-input" id>` and an optional `<p class="tp-help">`.
- Inputs are 48px tall with a 12px radius. Mark errors with `aria-invalid="true"` and say in the help text what to fix.
- Forms live on `plate-surface` (or the `ink` coloured pilot card), never directly on the dark `bg`.
- The submit button below a form is a full-width dark pill or `tp-btn--primary`.
