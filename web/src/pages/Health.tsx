import { useState } from "react";
import { MetricChart, type Series } from "../charts/MetricChart";
import { useTitle } from "../shell/Shell";
import { Mark, TableScroll } from "./marks";
import { usePageDataset, useRead } from "./useRead";

type Metric = { run_id: string; at: string; row_count: number | null; freshness_minutes: number | null; null_rate: Record<string, number | null> | null; incident_severity: string | null; flagged_metrics: string[] };
type Job = { run_id: string; period_end: string; attempt: number; job: string; status: string; duration_seconds: number | null };
type Test = { test: string; model: string; pass: number; warn: number; fail: number; error: number; last_failure: string };
type Reply = { stages: string[]; stage: string | null; metrics: Metric[]; jobs: Job[]; tests: Test[]; test_runs: number };

/** One chart per number: the row count, the freshness, and one null rate per column. A point is flagged only when that metric was. */
function measures(metrics: Metric[]): { title: string; rows: { run_id: string; at: string; value: number | null; flagged: boolean }[] }[] {
  const row = (m: Metric, value: number | null | undefined, metric: string) =>
    ({ run_id: m.run_id, at: m.at, value: value ?? null, flagged: (m.flagged_metrics ?? []).includes(metric) });
  const columns = [...new Set(metrics.flatMap((m) => Object.keys(m.null_rate ?? {})))].sort();
  return [
    { title: "Row count", rows: metrics.map((m) => row(m, m.row_count, "row_count")) },
    { title: "Freshness (minutes)", rows: metrics.map((m) => row(m, m.freshness_minutes, "freshness_minutes")) },
    ...columns.map((c) => ({ title: `Null rate · ${c}`, rows: metrics.map((m) => row(m, m.null_rate?.[c], `null_rate.${c}`)) })),
  ];
}

/** Every attempt is a point, so a repeated run id gets a number to stay unique. */
function unique(ids: string[]): string[] {
  const seen = new Map<string, number>();
  return ids.map((id) => {
    const n = (seen.get(id) ?? 0) + 1;
    seen.set(id, n);
    return n === 1 ? id : `${id} (attempt ${n})`;
  });
}

function series(rows: { run_id: string; at: string; value: number | null; flagged?: boolean }[]): Series {
  const ids = unique(rows.map((r) => r.run_id));
  const points = rows.map((r, i) => ({ run_id: ids[i], at: r.at, value: r.value, in_baseline: true }));
  const flagged = rows.map((r, i) => (r.flagged && r.value !== null ? i : -1)).filter((i) => i >= 0).pop();
  return { points, band: null, forming: null,
    anomaly: flagged === undefined ? null : { run_id: ids[flagged], value: rows[flagged].value } };
}

export function Health() {
  const { dataset, known, changes } = usePageDataset();
  const [stage, setStage] = useState("");
  useTitle("Health");
  const query = dataset ? `/api/health?${new URLSearchParams({ dataset, ...(stage ? { stage } : {}) })}` : null;
  const { data, problem } = useRead<Reply>(query, changes);

  const jobs = new Map<string, Job[]>();
  for (const j of [...(data?.jobs ?? [])].sort((a, b) => a.period_end.localeCompare(b.period_end))) {
    jobs.set(j.job, [...(jobs.get(j.job) ?? []), j]);
  }
  const total = (k: "pass" | "warn" | "fail" | "error") => (data?.tests ?? []).reduce((n, t) => n + t[k], 0);
  const noRuns = data && data.stages.length === 0 && data.jobs.length === 0 && data.tests.length === 0;

  return (
    <div className="page" data-state={problem ? "error" : data ? "ready" : "loading"}>
      <h1>Health</h1>
      {known && !dataset && (
        <>
          <p>No runs observed yet.</p>
          <p>Record one by calling <code>observe_run</code> from your pipeline, or run <code>sentinel observe-dbt</code> after a dbt build.</p>
        </>
      )}
      {dataset && <p className="hint">Dataset: {dataset}. Choose another with the picker at the top.</p>}
      {problem && <p className="problem" role="alert">{problem}</p>}
      {dataset && !data && !problem && <p role="status" className="hint">Loading health…</p>}
      {noRuns && <p>{`No runs of ${dataset} recorded yet.`}</p>}
      {data && !noRuns && (
        <>
          {data.stages.length > 0 && (
            <div className="field">
              <label htmlFor="health-stage">Stage</label>
              <select id="health-stage" className="input" value={data.stage ?? ""} onChange={(e) => setStage(e.target.value)}>
                {data.stages.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </div>
          )}
          {data.stage && (
            <section aria-labelledby="h-metrics">
              <h2 id="h-metrics">{`Measures at ${data.stage}`}</h2>
              {data.metrics.length === 0 && <p>No measures recorded for this stage yet.</p>}
              <div className="charts">
                {measures(data.metrics).map(({ title, rows }) => rows.some((r) => r.value !== null)
                  ? <MetricChart key={title} title={title} series={series(rows)} />
                  : <p key={title} className="hint">{`${title}: no values recorded at this stage.`}</p>)}
              </div>
            </section>
          )}
          <section aria-labelledby="h-jobs">
            <h2 id="h-jobs">Job durations</h2>
            {jobs.size === 0 && <p>No job timings recorded yet.</p>}
            <div className="charts">
              {[...jobs].map(([job, list]) => {
                const bad = list.filter((j) => j.status !== "success").map((j) => j.run_id);
                return (
                  <div key={job}>
                    <MetricChart title={`Duration of ${job} (seconds)`}
                      series={series(list.map((j) => ({ run_id: j.run_id, at: j.period_end, value: j.duration_seconds })))} />
                    {bad.length > 0 && <p className="hint">{`${job} did not succeed in: ${[...new Set(bad)].join(", ")}.`}</p>}
                  </div>
                );
              })}
            </div>
          </section>
          <section aria-labelledby="h-checks">
            <h2 id="h-checks">External checks</h2>
            {data.tests.length === 0 ? <p>No external checks recorded for this dataset.</p> : (
              <>
                <p className="strip">
                  <Mark kind="ok">{`${total("pass")} passed`}</Mark>
                  <Mark kind="warn">{`${total("warn")} warned`}</Mark>
                  <Mark kind="bad">{`${total("fail") + total("error")} failed`}</Mark>
                  <span className="hint">{`over the last ${data.test_runs} runs`}</span>
                </p>
                <TableScroll label="External checks by test"><table className="chart-table">
                  <thead><tr><th scope="col">Check</th><th scope="col">Model</th><th scope="col">Passed</th><th scope="col">Warned</th><th scope="col">Failed</th><th scope="col">Last problem</th></tr></thead>
                  <tbody>
                    {data.tests.map((t) => (
                      <tr key={`${t.model}/${t.test}`}>
                        <th scope="row">{t.test}</th><td>{t.model}</td><td className="num">{t.pass}</td><td className="num">{t.warn}</td>
                        <td className="num">{t.fail + t.error}</td><td>{t.last_failure}</td>
                      </tr>
                    ))}
                  </tbody>
                </table></TableScroll>
              </>
            )}
          </section>
        </>
      )}
    </div>
  );
}
