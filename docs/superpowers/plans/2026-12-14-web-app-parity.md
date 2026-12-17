# Web app parity with the Streamlit dashboard

Each item of the spec's "What the first version covers" list, compared side by side on copies of the same seeded store.
`ok` means it matched; `fixed (P#)` means a gap was found and closed in fix round 1.

1. Incidents (start page)
   - Order (attention, severity, newest) and the count in other datasets: fixed (P2). The "newest" sort and the row age used the run period (2024 in the demo, "1074 days ago"); both now use the detection time, as Streamlit's "Detected" does.
   - Views, search, filters: ok. Streamlit also has a Snoozed view and an All view; the spec lists three views (needs attention, confirming, closed), so the web app keeps three. Snoozed incidents appear under needs attention when they come back and under closed or search otherwise. Not a gap against the spec.
   - Row contents (severity, stage, age, status, last decision, new/came back): fixed (P2) for the age and the new mark; the rest ok.
   - Five header figures and audit chain: ok.
   - Last observed run per dataset: ok.
2. Contract panel: ok.
3. Incident page
   - Headline, short id: ok. Severity in the header: added (D4).
   - AI report states: fixed (P4). A rules-only install showed "being written" then "failed" because the provider check ignored the missing key; it now follows the AI settings page's key rule, and local providers (ollama, vllm) need none.
   - Anomalies and charts: fixed (P3, D3, D5, D6). Charts are titled "metric · stage", sized to their box, with the label clear of the line and a square marker.
   - Context, related incidents, outcome block, no-later-metric warning: ok.
   - Timeline, Copy link, Copy summary: ok.
4. Deciding (flow, preview, reject, snooze, change fix, no redraw, no bulk approve): ok. Refusal text showed literal backticks: fixed (D10).
5. Health: fixed (P5, P6). The null-rate chart now has one chart per column and numbers only; an anomaly is marked only on the metric that was flagged.
6. Pipeline flow (graph, list, run picker, demo controls only for the demo dataset): ok. Run picker no longer clipped, narrow layout stacks (D9).
7. Audit log (newest first, filters, verify, download): ok. Table scrolls inside its own region at 320 px (D2).
8. AI settings (provider, model, address, key yes/no, Test connection): ok. A missing key shows as a warning, not critical (D7).

Server-side: the private link and mode lines were not shown when stdout is piped (Docker, journal): fixed (P1), flushed.
