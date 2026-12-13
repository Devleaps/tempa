# Tempa Design System

> Files: `tokens.json` (source of truth), `tokens.css` (CSS custom properties per theme), `components/bundle.css` (the `tp-` classes), `components/<Name>/README.md` (usage per component), `assets/logos/` (official marks) and `index.html` (open it in a browser to see every component in all three themes).

Tempa is Devleaps' federated factory: developers keep their own AI subscriptions, and Tempa forges the company's standards, guardrails and shared context into every agent they run. This system dresses the Tempa website and the Tempa control plane. It is built around one idea, **the forge**: dark charcoal surfaces lit by a single hot colour, heavy stamped type, and verdicts that are hotter the stricter they are.

The system ships **three themes** that share every token name, component and rule. Only the colour values change:

| Theme id | Name | Accent | Character |
| --- | --- | --- | --- |
| `orange` | Forge orange | `#FF7A1A` | Molten metal. The default. |
| `temper` | Temper blue | `#5B8CFF` | The tempering sequence: straw, bronze, purple, blue. Calmer, more enterprise. |
| `red` | Devleaps red | `#FF4648` | The official Tempa logo red, closest to the parent brand. |

Pick one theme per product surface and keep it. Never mix accents from two themes on one screen.

## Using it in code (Claude Code)

1. Load the fonts from Google Fonts:
   `https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,400..900&family=Hanken+Grotesk:wght@400;500;600&family=Martian+Mono:wght@400;500&display=swap`
2. Load `tokens.css` (generated from `tokens.json`; regenerate it if you change the tokens), then `components/bundle.css`.
3. Set the theme on the root: `<html data-theme="orange">`, `"temper"` or `"red"`. With no attribute you get Forge orange.
4. Wrap the app in `.tp-root`, and build from the `tp-` classes documented per component. In Tailwind or another styling layer, map utilities to the CSS custom properties (`var(--accent)`, `var(--surface)`), never to raw hex values, so a theme switch keeps working.
5. Every colour, radius and space in new UI comes from a token. If you need a value that is not here, add a token first.

Tempa is **dark-first in every theme**. The website is always dark; its one light area is the *plate* section (below). The control plane (the console) also has a **light mode** that people can pick, in every theme: same token names, a cooled-steel ground built from the plate's greys, and the theme's `plate-accent-ink` as the accent, with white text on it. Its values live in `web/src/app/globals.css` (see `docs/web.md`, Themes); they are not part of `tokens.json` yet.

## Voice and content

- Write the way an engineer explains something to a peer: plain, specific, in flowing sentences rather than clipped fragments.
- No em dashes. Use commas, colons or a new sentence.
- Name things by what people recognise: *profile*, *policy*, *team*, *repo*, *verdict*. The internal company knowledge base is "the second brain"; never name internal Devleaps applications in public copy.
- Verbs on buttons say what happens: "Join the pilot", "Request a pilot seat", "Open the control plane".
- Use the forge vocabulary sparingly and only where it means something: *forge*, *anvil*, *temper*, *strike while it's hot*. One forge metaphor per section is plenty.
- Never invent numbers. Product mockups label sample data as sample data.
- Team is the lowest grain: never show or imply a named developer in KPI or decision UI.

## Colour

- `bg` is the page; `surface` holds cards and consoles; `surface-raised` is for bands and tracks; `surface-selected` marks the one selected thing.
- `accent` is precious. Per screen: the primary button, the anvil mark, at most one highlighted word in the headline, section eyebrows and one data highlight. Never use it as a background for large areas.
- Text on `accent` is always `on-accent`: near-black on the dark accents (white on them fails contrast in all three themes), white on the deeper accents of the console's light mode.
- `glow` is the forge light: one radial gradient per screen, behind the hero console or the control-plane hub. It is the only gradient besides the heat scale.
- The **plate** is the one light section per page ("cooled steel"): `plate` background with `radius-xl` top corners, `plate-surface` cards, `plate-ink` text and `plate-accent-ink` for accent-coloured text. It is never sand, cream or beige.

### Derived themes for branded clients

A partner can brand one of its clients (#676): a display name, logos and an accent with an optional second accent. The client keeps the Tempa design system; only the accent family is replaced, in both modes, and the grounds, ink, status and verdict colours stay the theme's.

tempa-api derives the tokens from the partner's colours (`api/tempa_api/services/branding.py`, `derive`):

| Token | Dark mode | Light mode |
| --- | --- | --- |
| `accent` | the colour, moved towards white until it reads at 4.5:1 on every dark ground of the three themes (`bg`, `surface`, `surface-raised`, `surface-selected`) and its `on-accent` reads at 4.5:1 on it | the colour, moved towards black until it reads at 4.5:1 on the light grounds and white text on it reads at 4.5:1 (it is also `plate-accent-ink`) |
| `accent-hover` | the accent 15% towards white, when it still passes; else the accent | the accent mixed 82% with black, as for the Tempa themes |
| `on-accent` | near-black (`#0c0b0a`) or white, whichever reads better | white |
| `accent-2`, `focus` | the second accent, moved towards white until 4.5:1 (the theme's own without one) | the second accent, moved towards black until 4.5:1 (`focus` is the accent) |
| `glow`, `shadow-ember`, `plate-accent-tint` | from the accent with `color-mix`, as in the themes | the same, from the light accent |

Text needs 4.5:1 and borders and controls 3:1 (#621); every derived colour meets 4.5:1, so both hold. A colour that had to move is reported, one sentence per mode, in the branding's `adjustments` and under the partner's preview; the saved colour stays as entered. Colours are only ever `#rrggbb` hex values, never free CSS.

tempa-web paints them on the server: the element with `data-brand` (the console's shell, the sign-in and invite pages, the partner's preview panes) carries the derived values as `--brand-*` custom properties, and `globals.css` ("Branded tenants") maps them onto the tokens per `data-mode`, one attribute more specific than the theme and light-mode rules. No `data-brand`, no change: an unbranded tenant looks exactly as before. Every branded surface says "Powered by Tempa · Devleaps" with the mark; it cannot be turned off. In a branded console it sits at the foot of the side menu (and the phone drawer) where the theme picker is for everyone else: the derived accent overrides the theme's, so a picker would change nothing. The Dark / Light / System switch under it stays, since the derived tokens exist for both modes.

### Verdict colours: the heat scale

Policy outcomes are ordered by heat, and the hottest verdict wins: **deny > ask > guidance > allow > defer**.

| Verdict | Token | Meaning |
| --- | --- | --- |
| DENY | `verdict-deny` | Blocked; the agent is told why and what to do instead. |
| ASK | `verdict-ask` | A human confirms first; also the default decision. |
| GUIDANCE | `verdict-guidance` | Allowed, with the standard handed to the agent as context. |
| ALLOW | `verdict-allow` | Known safe work runs without interruption. |
| DEFER | `verdict-defer` | No opinion; the harness's own permissions decide. |

Always print the verdict word next to its colour; colour alone never carries the meaning. In **Devleaps red** the accent and `verdict-deny` are the same red, so keep the accent away from deny-adjacent UI there. In **Temper blue** `verdict-allow` equals the accent on purpose, following the tempering sequence.

## Typography

Three families, each with one job:

- **Archivo** (display, variable width): headlines, verdicts and the TEMPA wordmark in text. Always widened with `font-stretch` (112% for section headlines, 118% for the hero, 125% for verdicts and the wordmark) and set tight: negative tracking, leading 0.9 to 1.0. Use `.tp-display`, `.tp-headline`, `.tp-title` and `.tp-verdict`, which carry the width.
- **Hanken Grotesk** (body): everything people read in sentences, plus buttons, labels and nav.
- **Martian Mono** (utility): commands, policy ids, repo and profile paths, timestamps, versions and UPPERCASE eyebrows. Keep it small (10 to 13px); it is wide.

Headlines use sentence case, except the stamped verdicts and the wordmark. Body text stays under about 65 characters per line; hero leads max out at 720px.

## Space, shape and layout

- Spacing runs on `space-1` to `space-10` (4px to 160px). Sections breathe: `clamp(96px, 11vw, 160px)` vertical padding. Gutters are at least `space-4`.
- Corners are soft and industrial: `radius-s` for inputs and rows, `radius-l` for consoles and panels, `radius-xl` for section caps, `radius-pill` for every button, chip, nav bar and segmented control.
- No drop shadows on cards. Depth comes from surfaces, borders and the glow. `shadow-ember` is only for the 7px live dot.
- Content max width is 1240px. The website nav is a floating pill, sticky at the top.
- Hover lifts by 1 to 2px; motion is 180 to 200ms ease and is removed under `prefers-reduced-motion`.

## Signature patterns

- **The Anvil**: a console where a list of agent actions sits beside a stage that stamps the verdict in huge type, with the glow tinted by that verdict. This is the hero of the site and the first thing to reach for when explaining Tempa.
- **The heat scale**: a vertical bar running from `verdict-deny` to `line-strong` beside the five verdict cards.
- **Federation hub**: developer cards on either side of a central control-plane card that lights up (accent border and glow) when Tempa is on.
- **Layered profiles**: an indented tree of tenant, opco, department, team and repo beside the effective-profile table, on a plate section.

## Iconography and logo

- Icons are simple 1.5 to 1.6px stroke line icons drawn in `currentColor`, 18 to 24px, rounded joins allowed. No emoji, no filled icon sets, no decorative unicode.
- The Tempa mark is a block-built anvil (five bars). The official files are in `assets/logos/`: red, white and black marks, wordmarks and lockups. Those official files stay red, white or black.
- Inside themed UI (nav, sidebar, hub) the mark may be drawn inline with `.tp-mark`, which fills it with the theme's `accent`. Never stretch, outline or add effects to the mark.
- The wordmark in UI can be set as text: "TEMPA" in Archivo 800 at 125% width with 0.06em tracking.
- Accessibility: every text pair here passes 4.5:1 on its intended ground in all three themes (3:1 for 24px+ text, borders and focus rings). Focus is a 2px `focus` outline with a 3px offset. Touch targets are at least 44px.
