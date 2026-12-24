# Better facts for the AI

**Goal:** the AI report gets the facts Sentinel has, no wrong ones, and never suggests a re-run that can't help.

**Why now:** in a 50-case test, the AI's misses came from missing or wrong facts, not from missing knowledge.

## What changes

1. **The error text reaches the AI.** `OperationalSignals.error_message` (optional). `load_dbt_run` fills it for a node that failed. Kept to 500 characters (both ends of a long one) with passwords in it hidden. The prompt calls it untrusted data, and the digest says when a re-run can help with it.
2. **Two wrong hints corrected** in `prompts._origin`:
   - nothing before the stage was measured: it can't be told whether the data arrived this way or the stage's own code did it;
   - the first stage's own job failed: said so, instead of "the data arrived this way";
   - a changed column that first appears at a transform: said as a changed column, not as a transform bug. `LINEAGE` rule 3 in the system prompt allows `schema_change` there.
3. **No pointless re-run.** `Reporter.generate_report` turns `rerun_job` into `manual` when `caused_by` is `schema_change`, or `pipeline_logic` unless a job failed without an error text (then it is a guess). A person can still choose a re-run.
4. **The column at every stage.** `ReasoningContext.columns_by_stage`: median, empty share and top values of the affected columns at each measured stage. Summaries only, no rows.

## Not now

A playbook of known failures, letting the AI run its own checks, a cheap model first, sending dbt SQL, any ban on re-runs in the system prompt (tried before: it also stopped good ones).

## Proof

Each change has a test that failed first. The same 12 problems go through the old and the new code, 3 Gemini answers each; 5 of them are controls that must not get worse. A change that makes the controls worse is taken out.
