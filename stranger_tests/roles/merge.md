# Merge the testers' reports

Each folder under `/in/` holds one tester's `report.md` and `steps.md`. Merge their findings into
`/out/merged.md`:

- List each problem once. When several testers hit the same problem, say which ones.
- Rank them: blocking first, then confusing, then minor.
- Keep the exact steps to reproduce and what was expected; quote exact errors.
- Don't invent findings, don't soften them, and don't add advice about Sentinel's code.
- Start with `## Findings`. Write nothing else to `/out`.
