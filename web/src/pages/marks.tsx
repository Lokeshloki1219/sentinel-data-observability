import type { ReactNode } from "react";
import { SeverityMark } from "./Incidents";

// ok is the check mark; warn is the Medium diamond and bad the Critical octagon, the same silhouettes as the severity marks
const SHAPE = {
  ok: <path d="M2.5 8.5 6.5 12.5 13.5 3.5" fill="none" strokeWidth="2.25" strokeLinecap="round" />,
  warn: <polygon points="8,1 15,8 8,15 1,8" />,
  bad: <polygon points="5,1 11,1 15,5 15,11 11,15 5,15 1,11 1,5" />,
};

/** A table that keeps its own width: it scrolls sideways inside a labelled, focusable region instead of the page. */
export function TableScroll({ label, children }: { label: string; children: ReactNode }) {
  return <div className="table-scroll" role="region" aria-label={label} tabIndex={0}>{children}</div>;
}

/** A state as a silhouette plus words, so it never rests on colour alone. */
export function Mark({ kind, children }: { kind: keyof typeof SHAPE; children: ReactNode }) {
  return (
    <span className={`mark mark-${kind}`}>
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">{SHAPE[kind]}</svg>
      {children}
    </span>
  );
}

const NOT_RUN: Record<string, string> = { failed: "Failed", skipped: "Skipped", upstream_failed: "Did not run", running: "Still running", retrying: "Retrying" };

/** How a step or a run did: its worst problem, else how its job ended, else OK. */
export function StepState({ severity, handled = false, job }: { severity: string | null; handled?: boolean; job?: string | null }) {
  if (!severity && job && NOT_RUN[job]) return <Mark kind="warn">{NOT_RUN[job]}</Mark>;
  if (!severity) return <Mark kind="ok">OK</Mark>;
  return <><SeverityMark severity={severity} />{handled && <span className="hint"> handled</span>}</>;
}

/** A cell of a table that turns into stacked cards on a phone, where *label* stands in for the hidden header. */
export function Cell({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return <td data-label={label} className={className}><span>{children}</span></td>;
}

/** What to do before anything has been recorded. */
export function ConnectFirst() {
  return (
    <div className="connect">
      <p>Sentinel has not seen a run yet. Add one call at the end of your pipeline:</p>
      <pre><code>{`observe_run(store, contract, period_end=run_end,\n            stages={"orders": orders_df})`}</code></pre>
      <p>With dbt, run <code>sentinel observe-dbt</code> after the build. With Airflow, add Sentinel's task at the end of the DAG.</p>
    </div>
  );
}
