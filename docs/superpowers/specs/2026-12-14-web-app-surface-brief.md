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
  - The queue and the case are on one screen: the incident list stays on the left, and the chosen incident fills the right.
  - Each incident leads with the measured line leaving its band.
  - The decision sits directly under the evidence it rests on.
  - It refuses the observability-dashboard default: dark tiles of KPI numbers, neon status lights, card grids about the data instead of the data.
- **OWN-WORLD:** gauge-station paperwork.
  - Survey-film ground with white panels separated by hairlines, not shadows.
  - Blue-black ink, and one blue recording line.
  - The normal band is a pale accent tint.
  - Graded marks (octagon, triangle, diamond, outlined circle, check) carry severity and status with their word.
  - Atkinson Hyperlegible, with tabular numbers in every table, axis and timestamp. Mono only for ids, stages and column names.
  - One 0.25rem radius. Flat.
- **STORY:**
  - **On the incident view**, the engineer opens the Slack link. The split opens with that incident selected, and they read, in one viewport:
    - what changed (the value against its normal range, on the chart);
    - how bad it is (severity chip);
    - why (the AI's cause and confidence).
  - They preview the suggested fix, which names its action, stage and row count. Then they approve it, typing the short id when the gate asks.
  - They see what happens next ("closes after 3 clean runs") and can undo.
  - They move to the next incident by choosing it in the list. The list keeps its place and filters.
  - **With nothing selected**, the right side tells "nothing ran" apart from "ran clean", by naming the last run and when it happened.
- **FIRST VIEWPORT:**
  - **Incidents at 1280×800, one incident selected:**
    - A slim top bar: wordmark, dataset picker, Incidents / Health / Flow / Audit / AI settings, "updated 02:14", theme toggle, signed-in name.
    - **Left, a list pane about 340px wide**, with its own scroll:
      - view tabs (Needs attention / Confirming / Closed) and search at the top, plus the header figures as one compact line of labelled numbers;
      - then one item per incident: severity mark + word, age, a plain headline, and the stage (mono) with its status;
      - the selected item has the band tint and a 2px accent outline, and is `aria-current="true"`.
    - **Right, the incident**, with its own scroll:
      - a headline row with the short id in mono, the plain-sentence headline, and the status, with Copy link next to it;
      - the metric chart, about 210–240px tall, with the band, hollow excluded runs, and the anomaly marked by shape and label;
      - straight under the chart, the decision strip: the suggested fix and preview count, the typed-id field when the gate asks, and the primary button that names the fix ("Quarantine 1,204 rows");
      - then the reject, snooze and fix-by-hand choices as a row of secondary buttons;
      - then the AI report (cause, confidence, evidence) and the timeline.
  - **Routes:** `/` shows the split with nothing selected, and `/incidents/:id` shows it with that incident selected. Both stay linkable from Slack and from Copy link.
  - **Selecting** an incident changes the URL (with a history entry), loads the right side, and moves focus to the incident headline. The list stays where it was.
  - **Below 64rem:** the split becomes two screens. The list is the page, and choosing an item opens the incident full width with a "Back to incidents" link that returns to the same scroll position and filters.
- **FORM:** Inbox split. One screen on wide displays, list left and incident right, with the decision strip under the chart. The user chose it (option B of 3: record first, inbox split, case file) after seeing the samples. seed: none (unavailable).
  - Trade-off accepted: the chart is shorter and the decision is a strip, not a rail, in exchange for working through incidents without leaving the list.
  - Polling rule for this form: new list items wait under a "2 new: show" button and never shift the selected item. The right side never redraws while a decision is in progress.
  - Signature interaction: the decision strip's preview → confirm → result sequence. The result message takes focus, and Undo sits beside it.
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
