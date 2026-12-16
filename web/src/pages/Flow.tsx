import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { useTitle } from "../shell/Shell";
import { formatTime } from "../time";
import { Mark } from "./marks";
import { usePageDataset, useRead } from "./useRead";

type Stage = { id: string; label: string; status: string; badges: string[]; correlated_from: string | null };
type FlowReply = {
  run_id: string; dataset: string; stages: Stage[];
  incidents: { id: string; short_id: string; dataset: string; severity: string; status: string; headline: string }[];
};
type Run = { run_id: string; period_end: string; attempt: number; superseded: boolean };

const DEMO = "transactions"; // the built-in demo's dataset
// the keys the server accepts (sentinel/pipeline/demo.py); it checks them again
const FAULTS: [string, string][] = [
  ["none", "None (clean run)"], ["row_drop", "row_drop (data: volume)"], ["column_null", "column_null (data: nulls)"],
  ["schema_change", "schema_change (data: schema)"], ["distribution_shift", "distribution_shift (data: drift)"],
  ["stale_data", "stale_data (data: freshness)"], ["operational_cause", "operational_cause (pipeline → data)"],
  ["duplicate_rows", "duplicate_rows (data: uniqueness)"], ["out_of_range", "out_of_range (data: validity)"],
  ["oom", "oom (pipeline: out-of-memory)"], ["timeout", "timeout (pipeline: timeout)"],
  ["slow_job", "slow_job (pipeline: compute)"], ["retry_storm", "retry_storm (pipeline: retries)"],
];
const STATE: Record<string, { kind: "ok" | "warn" | "bad"; text: string }> = {
  healthy: { kind: "ok", text: "Healthy" },
  data_error: { kind: "warn", text: "Data error" },
  pipeline_error: { kind: "bad", text: "Pipeline error" },
};
const state = (s: string) => STATE[s] ?? { kind: "warn" as const, text: s };

function DemoControls({ onRan }: { onRan: (runId: string) => void }) {
  const [fault, setFault] = useState("none");
  const [going, setGoing] = useState(false);
  const [done, setDone] = useState("");
  const [problem, setProblem] = useState("");

  async function run() {
    setGoing(true); setDone(""); setProblem("");
    try {
      const r = await api<{ run_id: string; label: string; incidents: number }>("/api/demo/run", { method: "POST", body: { fault } });
      const n = r.incidents === 0 ? "No incidents opened" : r.incidents === 1 ? "1 incident opened" : `${r.incidents} incidents opened`;
      setDone(`Ran a batch with ${r.label}. ${n}. Run ${r.run_id}.`);
      onRan(r.run_id);
    } catch (e) {
      setProblem((e as ApiError).error);
    } finally {
      setGoing(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="demo-h">
      <h2 id="demo-h">Demo batch</h2>
      <p className="hint">Run one batch of the built-in demo through its four stages, with a fault injected if you like.</p>
      <div className="form-row">
        <div className="field">
          <label htmlFor="demo-fault">Inject fault</label>
          <select id="demo-fault" className="input" value={fault} disabled={going} onChange={(e) => setFault(e.target.value)}>
            {FAULTS.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </div>
        <button type="button" className="button button-primary" disabled={going} onClick={run}>{going ? "Running…" : "Run a batch"}</button>
      </div>
      <p role="status" className="hint">{going ? "Running a batch. This takes a few seconds." : done}</p>
      {problem && <p className="problem" role="alert">{problem}</p>}
    </section>
  );
}

export function Flow() {
  const { dataset, known, changes, params } = usePageDataset();
  const [, setParams] = useSearchParams();
  const [list, setList] = useState(false);
  useTitle("Flow");
  const demo = dataset === DEMO;
  const runs = useRead<Run[]>(dataset ? `/api/runs?${new URLSearchParams({ dataset })}` : null, changes);
  const wanted = params.get("run") ?? "";
  const runId = runs.data?.find((r) => r.run_id === wanted)?.run_id ?? runs.data?.[0]?.run_id ?? null;
  const flow = useRead<FlowReply>(runId ? `/api/flow?${new URLSearchParams({ run_id: runId })}` : null, changes);

  function pick(id: string) {
    setParams((p) => { const n = new URLSearchParams(p); n.set("run", id); return n; });
  }
  const label = (r: Run) => `Period ends ${formatTime(r.period_end).text} · attempt ${r.attempt}${r.superseded ? " · replaced" : ""} · ${r.run_id}`;
  const stages = flow.data?.stages ?? [];
  const name = (id: string) => stages.find((s) => s.id === id)?.label ?? id;
  const problem = runs.problem || flow.problem;

  return (
    <div className="page" data-state={problem ? "error" : flow.data ? "ready" : "loading"}>
      <h1>Flow</h1>
      {known && !dataset && (
        <>
          <p>No runs observed yet.</p>
          <p>Record one by calling <code>observe_run</code> from your pipeline, or run <code>sentinel observe-dbt</code> after a dbt build.</p>
        </>
      )}
      {dataset && <p className="hint">Dataset: {dataset}. Choose another with the picker at the top.</p>}
      {demo && <DemoControls onRan={(id) => { runs.reload(); pick(id); }} />}
      {problem && <p className="problem" role="alert">{problem}</p>}
      {dataset && !runs.data && !problem && <p role="status" className="hint">Loading runs…</p>}
      {runs.data && runs.data.length === 0 && (
        <p>{demo ? "No runs yet. Run a batch above to begin." : `No runs of ${dataset} recorded yet.`}</p>
      )}
      {runs.data && runs.data.length > 0 && (
        <>
          <div className="field">
            <label htmlFor="flow-run">Run</label>
            <select id="flow-run" className="input" value={runId ?? ""} onChange={(e) => pick(e.target.value)}>
              {runs.data.map((r) => <option key={r.run_id} value={r.run_id}>{label(r)}</option>)}
            </select>
          </div>
          {flow.data && (
            <>
              <div className="chart-head">
                <h2>Stages</h2>
                <button type="button" className="button" aria-pressed={list} onClick={() => setList(!list)}>
                  {list ? "Show as graph" : "Show as list"}
                </button>
              </div>
              {stages.length === 0 && <p>This run recorded no stages.</p>}
              {stages.length > 0 && !list && (
                <ol className="flow" aria-label="Stages in run order">
                  {stages.map((s) => (
                    <li key={s.id} className={`flow-stage flow-${s.status}`}>
                      <strong>{s.label}</strong>
                      <Mark kind={state(s.status).kind}>{state(s.status).text}</Mark>
                      {s.badges.map((b) => <span key={b} className="hint">{b}</span>)}
                      {s.correlated_from && <span className="hint">{`Caused by ${name(s.correlated_from)}`}</span>}
                    </li>
                  ))}
                </ol>
              )}
              {stages.length > 0 && list && (
                <table className="chart-table" aria-label="Stages">
                  <thead><tr><th scope="col">Stage</th><th scope="col">Status</th><th scope="col">Findings</th><th scope="col">Caused by</th></tr></thead>
                  <tbody>
                    {stages.map((s) => (
                      <tr key={s.id}>
                        <th scope="row">{s.label}</th>
                        <td><Mark kind={state(s.status).kind}>{state(s.status).text}</Mark></td>
                        <td>{s.badges.join(", ")}</td>
                        <td>{s.correlated_from ? name(s.correlated_from) : ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <h2>Incidents in this run</h2>
              {flow.data.incidents.length === 0 ? <p>No incidents in this run.</p> : (
                <ul className="plain">
                  {flow.data.incidents.map((i) => (
                    <li key={i.id}>
                      <Link to={{ pathname: `/incidents/${encodeURIComponent(i.id)}`, search: `?${new URLSearchParams({ dataset: i.dataset })}` }}>
                        {`${i.headline} (${i.short_id})`}
                      </Link>{" "}
                      <span className="hint">{`${i.severity} · ${i.status.replace(/_/g, " ")}`}</span>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}
