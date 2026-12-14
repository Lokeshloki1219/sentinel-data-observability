# Design: tidy-up before the release (short)

Status: settled with the user on 2026-12-14 ("A, save first"). Base: `main` at `cf3e43f`.

## Intent

Five small fixes found while reviewing PRs #12 and #13, done before the release so the release and
the web app build on them:

1. **The AI report and the Slack post come after the run is saved.** Today `process_run` holds
   one transaction (and, with DuckDB, the file) while the LLM writes its report and while Slack
   posts. A slow provider makes the dashboard and other runs wait. Slack can also announce an
   incident whose run is later rolled back.
2. **True/false key columns work.** A boolean column in `key_columns` crashes `compute_metrics`
   today (`np.percentile` refuses booleans). Count true as 1 and false as 0, so the mean is the
   share that are true.
3. **"Not a problem" reads only the incidents it needs.** Today it loads up to 100,000 incidents
   to find which runs and stages another incident still holds.
4. **`copy-store` writes in batches**, not one INSERT per row.
5. **New stores stop creating the unused `resolutions` table.** `resolution_log` replaced it.
   Existing stores keep it, and `copy-store` skips it.

After merge: rebuild the Docker example's image from `main`. It still runs PR #12's code from an
old worktree.

## Approaches (for item 1)

- **A. Save first, then the report (chosen by the user).** The incident is saved and committed
  without a report. The report is written outside any transaction. A short second write stores
  it, and status and gate changes apply only if nobody has decided on the incident meanwhile.
  Slack posts after that.
- B. Keep one transaction but move Slack after commit. It fixes Slack, but runs still wait on
  the LLM.
- C. A background worker writes reports. It adds a queue and a process to run, which is too much
  for a library.

## Design of item 1

- `process_run(manifest, store, intent, memory_store=None, reporter=None, slack_webhook="",
  auto_resolve=True)` runs in three phases:
  1. In one transaction: everything it does today except the report, gate and Slack. New
     incidents are saved with `status=open` and no report. Auto-resolution stays in this
     transaction.
  2. Only when a reporter is given, for each new incident: `reporter.generate_report(ctx)` is
     called outside any transaction. If it raises an exception, the result counts as an invalid
     report. Then a short transaction stores the result:
     - If the stored incident is still `open` with no report, it applies what `_build_incident`
       applies today: `report_invalid`, the target rewrite, the gate and `awaiting_approval`.
     - Otherwise it only attaches the report and logs it. A decision made meanwhile stands.
  3. Slack posts for the incidents, after the commit.
- **My call: with DuckDB the file is let go during the reports.** A new
  `SentinelStore.released()` closes the connection and reopens it afterwards, waiting like the
  constructor does. This way the dashboard and other runs aren't blocked by the LLM. It does
  nothing for `:memory:` and Postgres; a Postgres transaction lock already ends at commit. It
  refuses to run inside an open transaction.
- When `process_run` is itself called inside an outer transaction (a rerun from an approval
  calls it with `reporter=None`), nothing is released and phases 2–3 run inside it.
- Audit: `incident_created` keeps its detail, with the rules-only severity and `open` status.
  `report_generated` gains `severity`, `status_after` and `llm_target_rewritten` when there was
  a rewrite. `gate_evaluated` is logged in phase 2.

## Left to the builder

Helper names inside the orchestrator; the batch size for `copy-store` (around 1,000 rows).

## Verification

Tests for each item (see the plan). The full suite on DuckDB and Postgres. One real run with
Gemini (free) on the NYC 311 sample, which writes a report after the save.
