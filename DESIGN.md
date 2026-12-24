# Sentinel design system

One system for the public website (`site/`) and the self-hosted web app. The values live in
[`design/tokens.css`](design/tokens.css); this file says why they are what they are and how to use
them. Change a colour here and in the tokens together, then run:

```sh
node design/check-contrast.mjs   # prints "contrast ok (light, dark)" or names each failing pair
```

## Direction: the usual package site, done well

The site looks like the Python packages data engineers already install: a white page, one blue
accent, the code in the hero, plain rows of facts, a quiet sticky bar with the version. The bar is
the craft of Polars, Pydantic and dlt, played straight. (Chosen by the project owner on
2026-12-15 over two invented worlds, a railway signal box and a run log, after the earlier
"Control room" and "Blueprint" pages read as AI-made.)

- **Thesis.** The product is the hero. Every page leads with the thing itself (the call you add,
  an incident and its evidence, a command that installs it), never a mood picture, a stat strip
  or a card grid about it.
- **Scene.** An on-call data engineer reads this at a desk in daylight most of the time, in a dark
  room at 3 a.m. some of the time. Light is the default (`:root`); dark follows the system setting
  or the docs' toggle. Both themes are checked.
- **Pages.** Home, How it works, What it catches, Integrations, Web app, Get started, then the docs.
  Each page answers one question and ends with a link to the next. Home: headline, one sentence and
  `pip install`; the incident screen; one row each for what it finds, how it asks and what it fits.
  No customer or public data set stands in for the product: NYC 311 appears only in the docs' quick
  start. (Six pages approved by the owner on 2026-12-24.)
- **Pictures.** Real screenshots of the web app on sample data, taken by `site/scripts/app-shots.mjs`
  in both themes and at phone width, never drawn by hand. Take them again when the app changes.
- **Signature.** One line falls out of its expected range, and a square marks where it broke. The
  website's chart and the app's charts draw it the same way.
- **Bands.** Sections sit on white; some sit on a full-bleed band of `--sn-surface` (the grey of
  code blocks) between hairlines. No dark bands inside a light page, no glows.
- **Copy.** Plain statements with their facts. No slogan pairs ("X, not Y" as a headline), no
  one-line punches, no trailing periods on headings or buttons. The taste skill's copy checker
  (`copy-lint.mjs --kind software`) passes on every page.
- **What it refuses.** The observability-dashboard look (near-black with neon), the SaaS kit
  (gradients, glows, eyebrows, pills), invented worlds that need explaining, and the editorial look
  (cream, serif, terracotta).

## Anti-goals (never ship)

Copied from the plan's Global Constraints; both the site and the app hold to these.

- purple gradients
- glows
- floating blobs
- emoji labels
- a three-step trio of equal boxes (real steps run down one column)
- a grid of identical rounded icon cards
- all-caps labels over headings
- monospace micro-labels
- arrows on every link
- cream with terracotta
- near-black with one acid accent

Also from the spec: animation that only decorates or ignores "reduce motion"; text that waits on
JavaScript or animation; motion longer than five seconds that cannot be paused.

## Colour

Strategy: **restrained**. Tinted neutrals carry the page; the blue accent marks actions, links,
the current selection and Sentinel's own recording line, nothing else. Severity colours appear
only where there is a severity. Values are hex; contrast is WCAG 2.x against `--sn-bg` unless noted.

| Token | Role | Light | Dark |
|---|---|---|---|
| `--sn-bg` | page ground | `#ffffff` | `#121a21` |
| `--sn-surface` | code blocks, bands, panels, chart plot | `#f5f7f9` | `#1a242d` |
| `--sn-text` | body and headings | `#14212d` (16.3:1; 15.2 on surface) | `#e4eaef` (14.5; 13.0) |
| `--sn-text-muted` | secondary text, captions, axis ticks | `#4b5966` (7.2; 6.7) | `#9aa7b3` (7.2; 6.4) |
| `--sn-border` | control edges, table rules, input outlines | `#7a8794` (3.7; 3.4 on surface) | `#64727f` (3.6) |
| `--sn-accent` | links, primary buttons, selection, Sentinel's line | `#1f55c0` (6.2) | `#7ea2f2` (7.0) |
| `--sn-focus` | focus ring | `#173e94` (9.0) | `#a9c1ff` (9.8) |

Rules:

- Text uses only `--sn-text` and `--sn-text-muted`. Values, labels and legends never take a series
  or severity colour; a coloured mark beside them carries the identity.
- Primary button: `--sn-bg` text on `--sn-accent` (6.2:1 light, 7.0:1 dark). Secondary button:
  `--sn-text` on `--sn-surface` with a `--sn-border` edge.
- Links are `--sn-accent` and underlined in running text (`text-underline-offset: 0.18em`).
  No arrow glyphs after links.
- Hairlines that only separate (not control edges) may be lighter:
  `color-mix(in srgb, var(--sn-border) 45%, var(--sn-surface))`.
- Tints for selection, hover and the chart's normal band:
  `color-mix(in srgb, var(--sn-accent) 12%, var(--sn-surface))`. No gradients.
- Theme the browser surfaces too: `::selection` uses the accent tint, `accent-color` and
  `caret-color` use `--sn-accent`.

### Severity

Severity is never colour alone. Each level has a fixed shape (drawn as inline SVG, one 1.5px stroke
weight, filled with the colour) and its word, set in `--sn-text`. Each shape has its own
silhouette, so the grade reads in greyscale, in print and in forced-colours mode. Ratios are on
`--sn-bg` / `--sn-surface`.

| Level | Shape | Word | Light | Dark |
|---|---|---|---|---|
| `--sn-sev-critical` | octagon (stop sign) | Critical | `#853125` (7.9 / 8.5) | `#dc7c7e` (6.1 / 5.4) |
| `--sn-sev-high` | triangle | High | `#c77849` (3.1 / 3.4) | `#b65105` (3.5 / 3.1) |
| `--sn-sev-medium` | diamond | Medium | `#786909` (5.1 / 5.5) | `#ab9e09` (6.4 / 5.7) |
| `--sn-sev-low` | circle, outline only | Low | `#882baf` (6.4 / 7.0) | `#a773ef` (5.3 / 4.8) |
| `--sn-ok` | check mark | OK / Resolved | `#0c9794` (3.3 / 3.6) | `#21adae` (6.4 / 5.7) |

- Severity colours are reserved: never used for chart series, decoration or brand. `--sn-ok` and
  `--sn-chart-3` are both teals; the check mark keeps a status from passing for a series.
- In light, critical is the darkest mark (heaviest on paper); in dark it is among the brightest.
  High and medium trade lightness between themes so all five stay apart for colour-blind readers;
  the shape and word, not brightness, carry the ranking.
- `--sn-sev-high` and light `--sn-ok` clear 3:1 with little margin: marks only, never text, and
  never on a tint lower in contrast than `--sn-bg` / `--sn-surface`.

### Chart series

Six categorical slots in **fixed order**; assign by entity and never cycle or repaint when a
filter changes the count. A seventh series folds into "Other".

| Slot | Hue | Light | Dark |
|---|---|---|---|
| `--sn-chart-1` | blue (Sentinel's own metric) | `#2a64c8` (5.2) | `#5b8def` (5.4) |
| `--sn-chart-2` | orange | `#c45a12` (4.0) | `#e07a3a` (5.9) |
| `--sn-chart-3` | teal | `#00866f` (4.2) | `#1fae94` (6.3) |
| `--sn-chart-4` | ochre | `#9a7300` (4.0) | `#c29316` (6.3) |
| `--sn-chart-5` | magenta | `#c03c7a` (4.6) | `#e06aa0` (5.6) |
| `--sn-chart-6` | green | `#4e7a12` (4.7) | `#6fae3a` (6.5) |

Chart rules (from the `dataviz` method): one y-axis; 2px lines, markers at least 8px; recessive
grid in the hairline colour; a legend for two or more series and direct labels for up to four;
a table view or visible values for every chart. On the website, alerts on a chart are marked by
their severity shape and colour, named in the legend, and given an accessible label with the
measured and expected values. In the web app's metric chart, the anomaly is marked by colour, a
square (never a severity shape) and a text label, set beside the mark with a surface-coloured
halo. A normal range is drawn only from Sentinel's own baseline, day by day; where there was none
yet, nothing is drawn. Scatter-like charts, where every series touches every other, use slots 1
to 3 only.

### Validation

`dataviz`'s `validate_palette.js` (lightness band, chroma floor, CVD separation as OKLab ΔE×100
under protan/deutan simulation, normal-vision floor, 3:1 contrast), run against `--sn-bg`:

| Set | Light | Dark |
|---|---|---|
| chart 1–6, adjacent pairs | pass; worst CVD 9.9, normal 16.0 | pass; worst CVD 11.5, normal 18.5 |
| chart 1–3, all pairs | pass; worst CVD 10.8, normal 19.3 | pass; worst CVD 12.4, normal 19.1 |
| severity 4 + ok, all pairs | pass; worst CVD 9.1, normal 15.3 | pass; worst CVD 8.9, normal 15.5 |

The dark sets were validated against `--sn-surface` as well as `--sn-bg` (the lighter dark ground
is the harder one). `design/check-contrast.mjs` re-checks the WCAG ratios on every run (text and
accent ≥ 4.5:1, plus `--sn-bg` on `--sn-accent` ≥ 4.5:1; focus, border, severity, ok and chart
≥ 3:1; each on both `--sn-bg` and `--sn-surface`) and that both dark blocks define every colour
with the same values.

## Type

One family, chosen for reading under stress: **Atkinson Hyperlegible Next** (body, headings,
UI) and **Atkinson Hyperlegible Mono** (code, commands, identifiers), both by the Braille
Institute under the SIL Open Font License. Its letterforms keep `Il1`, `O0` and `rn/m` apart,
which matters when the text is a column name or a run id read at 3 a.m.

- **Loading.** `tokens.css` names the families but declares no `@font-face`; each consumer
  self-hosts the woff2 files (Latin subset, variable weight axis, `font-display: swap`) from the
  official release. No font CDN. Until a file arrives, or if it never does, the system stack in
  the token takes over, so the tokens work offline and in the app with no font files at all.
- **Stacks.** Body/display: `"Atkinson Hyperlegible Next", system-ui, -apple-system, "Segoe UI",
  Roboto, "Helvetica Neue", Arial, sans-serif`. Mono: `"Atkinson Hyperlegible Mono", ui-monospace,
  SFMono-Regular, "Cascadia Mono", Menlo, Consolas, "Liberation Mono", monospace`.
  `--sn-font-display` points at the body stack; headings differ by size and weight, not face.
- **Scale.** rem, ratio 1.2: 0.833, 1, 1.2, 1.44, 1.728, 2.074rem. The app and docs stay on this
  fixed scale. The site's own pages are
  larger: h1 `clamp(2.25rem, 1.5rem + 3.2vw, 3.625rem)`, h2 `clamp(1.625rem, 1.3rem + 1.2vw, 2.125rem)`.
- **Weights.** 400 body, 600 headings, buttons and labels. Nothing heavier.
  No italics for emphasis in headings; no single accented word in a headline.
- **Setting.** Body 1rem / 1.6, measure 65–72ch. Headings line-height 1.2, tracking
  `-0.01em`; `text-wrap: balance` on
  headings, `pretty` on paragraphs. More space above a heading than below it.
- **Case.** Sentence case everywhere: headings, buttons, labels, table headers. No all-caps labels.
- **Numbers.** `font-variant-numeric: tabular-nums` in tables, axes, timestamps and counts that
  align; proportional elsewhere.
- **Mono** is for things a user types or copies (commands, code, column names, run ids). Never for
  decoration, small labels or "technical" flavour.

## Space, shape, depth

- **Space.** 4px base: `--sn-space-1` 0.25rem, 2 0.5rem, 3 0.75rem, 4 1rem, 5 1.5rem, 6 2rem,
  7 3rem, 8 4rem. Tight inside a group (1–3), clear between groups (5–6), sections apart (7–8).
- **Radius.** `--sn-radius` 0.5rem on controls, code blocks and panels; 0.75rem on the site's app
  pictures and the frames that sit beside them. No pills.
- **Depth.** Flat by default: a surface sits on the ground by colour and a hairline, not a shadow.
  The one raised thing is an overlay (menu, the sample incident card):
  `0 1px 2px rgb(0 0 0 / 0.08), 0 8px 24px rgb(0 0 0 / 0.12)` in light, a hairline only in dark.
- **Layout.** Left-aligned text; one content column with a right rail where there is something to
  put in it (docs table of contents, incident evidence). No card grids as page structure.

## Motion

Motion explains a change of state; it never decorates (spec, "Rules for motion and interaction").

- `--sn-motion-fast` 160ms: hover, press, focus, toggles, tab switch, copy confirmation.
- `--sn-motion-slow` 320ms: something entering or leaving (the incident card sliding in, a panel
  opening, the chart line drawing a segment).
- `--sn-ease`: `cubic-bezier(0.16, 1, 0.3, 1)`, a fast start that settles. No bounce, no elastic.
- Animate `transform`, `opacity` and `clip-path`/stroke-dashoffset only; nothing that moves layout.
- **Reduced motion.** Under `prefers-reduced-motion: reduce` the tokens set both durations to 0ms,
  so token-driven transitions become instant; longer pieces check the media query
  themselves and show their final, still state.
- **Order.** Text and layout render first, without JavaScript; animation starts after, inside
  space already reserved, and never shifts what the reader is reading. No page-load choreography
  and no fade-up on every section.
- **Length.** Anything that runs longer than five seconds has a visible, keyboard-operable pause
  control from the start (WCAG 2.2.2), plays only while on screen, and stops when the tab is
  hidden.
- **Moments.** The sample incident on How it works changes state after your choice. Buttons step
  down 1px when pressed. Every other page and the docs are still;
  the app moves only in answer to the user.

## Components (shared basics)

- **Focus.** `outline: 2px solid var(--sn-focus); outline-offset: 2px` on every focusable thing,
  shown for keyboard focus (`:focus-visible`). Never removed.
- **Buttons.** Label is a verb naming the result ("Copy command", "Approve fix"). Heights 2.25rem
  (app) and 2.75rem (touch targets on the site). States: default, hover (accent tint or 8% darker
  fill), active, focus, disabled (`--sn-text-muted` on surface, no fill), loading (label stays,
  a small inline indicator replaces nothing).
- **Code and commands.** `--sn-font-mono` on `--sn-surface` with a hairline and `--sn-radius`;
  long lines scroll inside their own box (`overflow-x: auto`), never the page. Copy buttons say
  what happened ("Copied") and, when the clipboard is unavailable, select the text and say
  "Press Ctrl+C to copy".
- **Severity chip.** Shape + word, `--sn-text` on `--sn-surface`, hairline edge. Colour sits in
  the shape only.
- **Sample data.** Anything showing made-up incidents, rows or metrics carries a visible
  "Sample data" label in `--sn-text-muted`. Real data says where it came from instead.

## Web app components

The app's shared pieces, built in `web/src/` with classes from `web/src/app.css`. Later screens
reuse these rather than restyle them. Every colour comes from the tokens; the app adds only the
two mixes named above, as `--hairline` and `--tint`.

| Piece | Where | Use and rules |
|---|---|---|
| Shell | `shell/Shell.tsx` | Skip link to `#main`, then `header` (the bar), then `main`. Pages get `{ me, changes }` from `useOutletContext<ShellContext>()`; `changes` rises when `/api/changes` moves, so a page reloads its data on it. |
| Top bar | `.bar` | One slim line on wide screens, wrapping on narrow ones: wordmark, dataset picker, nav, status, theme toggle, name and Sign out. `--sn-surface` with a hairline under it. |
| Nav | `nav[aria-label="Main"]` | Incidents, Data (`/health`), Pipeline (`/flow`), Audit, AI settings. Every link keeps `?dataset=`. The current page has `aria-current="page"`, the accent colour and a 2px underline. |
| Dataset picker | `.bar-picker` | A labelled native `select`, filled from `/api/datasets`; "All datasets" clears `?dataset=`. Changing it keeps the page and drops `?run=`. |
| Status | `.bar-status` | "Updated HH:MM" (UTC in the title) from `usePoll`. A busy store says "Store busy, trying again shortly" in a `role="status"` region and is never an error page. |
| Theme toggle | `.button[aria-pressed]` | A real button labelled "Dark theme", pressed when dark; sets `data-theme` on `<html>` and remembers it in `localStorage`. `web/public/theme.js`, a classic same-origin script in `<head>`, applies it before the first paint (the CSP allows no inline script). |
| Buttons | `.button`, `.button-primary` | Secondary by default; one primary per decision. 2.25rem high, weight 700, a verb for a label. Hover: accent tint (primary moves toward `--sn-text`). A long label wraps and keeps its space above and below. Pressed toggle: tint and accent edge. Disabled: muted text, hairline edge, no fill. 160ms transitions only. |
| Fields | `.field`, `.input`, `.hint`, `.form-error` | Label above, optional hint (linked with `aria-describedby`), then the control. Server error sentences show as-is in an `aria-live="polite"` `.form-error`, in `--sn-text` bold, never colour alone. Submit buttons disable while a request is pending. |
| Panel | `.panel` | `--sn-surface`, hairline edge, `--sn-radius`; no shadow. Used for forms (sign-in, name prompt). |
| Inbox split | `shell/Split.tsx` | `/` and `/incidents/:id`. From 64rem: a 21.25rem (340px) list pane on `--sn-surface` and the incident on `--sn-bg`, each scrolling on its own, split by a hairline. Below 64rem: the list is the page; a chosen incident takes the full width with "Back to incidents" (keeps the query string). Both panes are named regions. |
| Sign-in | `shell/SignIn.tsx` | Name (`autocomplete="username"`) and password (`current-password`). After success it goes to `next` only when that is a path on this site and not sign-in itself. |
| Name prompt | `shell/NamePrompt.tsx` | Shown on a private-link session with no name; says decisions are recorded under it and posts to `/api/me/name`. |
| Placeholder | `pages/Placeholder.tsx` | A heading and one plain sentence for a page not built yet. No sample data. |
| Incident list | `pages/Incidents.tsx` | The inbox's left pane. View buttons (Attention, Confirming, Snoozed, Closed, All; `aria-pressed`), severity and search live in the URL, so Back restores them and the scroll place. One sentence sums up what needs attention and says whether the audit chain is intact. Each row is one link: severity mark (shape and word), age, headline, mono stage, status, and "New" or "Came back" text marks. The chosen row has the tint, a 2px accent outline and `aria-current="true"`. Polling updates shown rows in place; new rows wait behind "N new: show" in a fixed-height row, and a polite live region announces only count changes. |
| Contract panel | `pages/ContractPanel.tsx` | On Data, beside the measures: what the written contract expects, in words. |
| Page title | `useTitle()` in `shell/Shell.tsx` | Every route sets the tab to "<page> · Sentinel". One h1 per route at every width: on `/incidents/:id` the incident's heading is the h1 and the list's is an h2. |
