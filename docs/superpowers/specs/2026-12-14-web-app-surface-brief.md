# Web app screens: surface brief

Development-only brief for the web app's screens (Tasks 9–13 and 15 of
`docs/superpowers/plans/2026-12-14-web-app.md`). Product truth is in
`2026-12-14-web-app-design.md`. The visual system is in `DESIGN.md` and `design/tokens.css`,
which this brief inherits and never changes. Never copy any of this brief into shipped files:
source comments, DOM, data attributes or bundles.

- **Mode:** Operate. The visitor completes a task.
- **Audience:** an on-call data engineer.
  - Most often they arrive from a Slack link to one incident, at a desk in daylight.
  - Sometimes it is a dark room at 3 a.m.
  - A team lead scans the list to see whether anything ran and what needs a decision.
- **Job:** decide one incident safely.
  - See what changed and why the AI thinks so.
  - Preview the fix with its row count.
  - Approve, reject, snooze or undo, with their own name recorded.
- **Proof:** the real record, not claims about it:
  - the metric line against its normal band;
  - the counted rows;
  - the timeline of who did what.
- **Constraints:**
  - everything in the spec's "What the first version covers";
  - WCAG 2.2 AA, light and dark, reflow at 400% zoom;
  - no bulk approve, and no keyboard shortcut that approves;
  - severity is always shape + word;
  - polling never moves rows under focus and never redraws an open decision panel.
- **Untouched:** `DESIGN.md` tokens, type, radius and depth rules. The website (`site/`).

## Direction contract

- **THESIS:** The record is the work surface.
  - Each incident page leads with the measured line leaving its band.
  - The decision sits beside the evidence it rests on, in a fixed right rail.
  - It refuses the observability-dashboard default: dark tiles of KPI numbers, neon status lights, card grids about the data instead of the data.
- **OWN-WORLD:** gauge-station paperwork.
  - Survey-film ground with white panels separated by hairlines, not shadows.
  - Blue-black ink, and one blue recording line.
  - The normal band is a pale accent tint.
  - Graded marks (octagon, triangle, diamond, outlined circle, check) carry severity and status with their word.
  - Atkinson Hyperlegible, with tabular numbers in every table, axis and timestamp. Mono only for ids, stages and column names.
  - One 0.25rem radius. Flat.
- **STORY:**
  - **On the incident page**, the engineer opens the Slack link and reads, in one viewport:
    - what changed (the value against its normal range, on the chart);
    - how bad it is (severity chip);
    - why (the AI's cause and confidence).
  - They preview the suggested fix, which names its action, stage and row count. Then they approve it, typing the short id when the gate asks.
  - They see what happens next ("closes after 3 clean runs") and can undo.
  - **On the incidents page**, an empty list tells "nothing ran" apart from "ran clean", by naming the last run and when it happened.
- **FIRST VIEWPORT:**
  - **Incident page at 1280×800:**
    - A slim top bar: wordmark, dataset picker, Incidents / Health / Flow / Audit / AI settings, "updated 02:14", theme toggle, signed-in name.
    - Under it, a headline row: the short id in mono, a plain-sentence headline, the severity chip and the status.
    - A two-thirds main column. It starts with the metric chart, about 280px tall, with the band, hollow excluded runs, and the anomaly marked by shape and label. The AI report's cause and confidence sit right under it.
    - A one-third sticky right rail with the decision panel. Its primary button names the fix ("Preview: quarantine rows in cleaned"), and the reject, snooze and fix-by-hand choices sit under it as secondary buttons.
  - **Incidents page:**
    - The header figures sit as one inline row of labelled numbers with hairline dividers, not cards.
    - Then view tabs (Needs attention / Confirming / Closed), search and filters.
    - Then a dense table of incidents: severity mark + word, stage, short id, age, status, and last decision with its maker.
  - **Below 64rem:** the rail drops under the chart, and the decision panel stays reachable from a "Decide" link in the headline row.
- **FORM:** Record first. Two pages: a dense incidents table, and an incident page with a sticky decision rail. Offered as option 1 of 3 (record first, inbox split, case file); the user passed over the question, so the recommended option stands. seed: none (unavailable).
  - Signature interaction: the decision rail's preview → confirm → result sequence. The result message takes focus, and Undo sits beside it.
  - Motion grammar: 160ms state changes only (press, toggle, panel open), with nothing on page load.
- **FINISH:** "unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance"

## Design skills by task

| Task | Skills the builder loads |
|---|---|
| 9 Shell | `frontend-design`, `design:design-system` (app component inventory within DESIGN.md), impeccable `craft-floor.md` |
| 10 Incidents | `design-skills:ux-writing`, impeccable `craft-floor.md` |
| 11 Incident page | `dataviz`, `design-skills:ux-writing` |
| 12 Decision flow | `design-skills:interaction-design`, `design-skills:ux-writing` |
| 13 Other pages | `dataviz`, `design-skills:interaction-design` (empty, loading, error, busy and stale states) |
| 15 Finish | `design-skills:design-critique`, `design-skills:accessibility-audit` (WCAG 2.2), impeccable finish reviewer, `design-skills:design-elevation`, `unslop:unslop` |

`design:accessibility-review` checks WCAG 2.1, which `accessibility-audit`'s 2.2 check covers, so it
is only used if the audit cannot run.
