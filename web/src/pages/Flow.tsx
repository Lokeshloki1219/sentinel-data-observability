import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api";
import { FOLD_OVER, columns, reach, type Step } from "../flow/graph";
import { PipelineMap, StepList, stateOf, work } from "../flow/PipelineMap";
import { duration } from "../format";
import { useTitle } from "../shell/Shell";
import { formatTime, when } from "../time";
import { Cell, StepState } from "./marks";
import { Overview } from "./Overview";
import { usePageDataset, useRead } from "./useRead";

type FlowReply = {
  run_id: string; dataset: string; links_recorded: boolean; stages: Step[];
  incidents: { id: string; short_id: string; dataset: string; severity: string; status: string; headline: string; sentence: string }[];
};
type Run = {
  run_id: string; period_end: string; attempt: number; superseded: boolean; duration_seconds: number | null;
  severity: string | null; broke_at: string | null; incident_id: string | null; sentence: string | null;
};

const DEMO = "transactions"; // the built-in demo's dataset

function DemoControls({ onRan, first }: { onRan: (runId: string) => void; first: boolean }) {
  const [open] = useState(first); // open when there is nothing else to do; after that the reader decides
  const faults = useRead<{ key: string; label: string }[]>("/api/demo/faults", 0).data ?? [];
  const [fault, setFault] = useState("none");
  const [report, setReport] = useState(false);
  const [going, setGoing] = useState(false);
  const [done, setDone] = useState("");
  const [problem, setProblem] = useState("");

  async function run() {
    setGoing(true); setDone(""); setProblem("");
    try {
      const r = await api<{ run_id: string; label: string; incidents: number }>("/api/demo/run", { method: "POST", body: { fault, report } });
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
    <details className="demo" open={open}>
      <summary>Run a demo batch</summary>
      <p className="hint">Run one batch of the built-in demo through its four stages, with a fault injected if you like.</p>
      <div className="form-row">
        <div className="field">
          <label htmlFor="demo-fault">Inject fault</label>
          <select id="demo-fault" className="input" value={fault} disabled={going} onChange={(e) => setFault(e.target.value)}>
            {faults.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
          </select>
        </div>
        <label className="check"><input type="checkbox" checked={report} disabled={going} onChange={(e) => setReport(e.target.checked)} /> Write an AI report (uses your AI provider, may cost money)</label>
        <button type="button" className="button button-primary" disabled={going} onClick={run}>{going ? "Running…" : "Run a batch"}</button>
      </div>
      <p role="status" className="hint">{going ? "Running a batch. Other pages may say the store is busy until it finishes." : done}</p>
      {problem && <p className="problem" role="alert">{problem}</p>}
    </details>
  );
}

export function Flow() {
  const { dataset, changes } = usePageDataset();
  useTitle(dataset ? `Pipeline of ${dataset}` : "Pipeline");
  return dataset ? <DatasetPipeline key={dataset} dataset={dataset} /> : <Overview page="pipeline" changes={changes} />;
}

const label = (r: Run, i: number) => `${when(r.period_end)}${r.attempt > 1 ? `, attempt ${r.attempt}` : ""}${r.superseded ? ", replaced" : ""}${i === 0 ? ", latest" : ""}`;

function DatasetPipeline({ dataset }: { dataset: string }) {
  const { changes, params, setParams, goStep } = usePageDataset();
  const [list, setList] = useState(false);
  const [all, setAll] = useState(false);
  const panel = useRef<HTMLElement>(null);
  const toPanel = useRef(false);
  const demo = dataset === DEMO;
  const about = (more: Record<string, string> = {}) => `?${new URLSearchParams({ dataset, ...more })}`;
  const incident = (id: string) => ({ pathname: `/incidents/${encodeURIComponent(id)}`, search: about() });

  const runs = useRead<Run[]>(`/api/runs${about()}`, changes);
  const wanted = params.get("run") ?? "";
  const run = runs.data?.find((r) => r.run_id === wanted) ?? runs.data?.[0] ?? null;
  const flow = useRead<FlowReply>(run ? `/api/flow?${new URLSearchParams({ run_id: run.run_id })}` : null, changes);
  const steps = flow.data?.stages ?? [];
  const linked = flow.data?.links_recorded ?? false;
  const found = reach(steps);
  const chosen = steps.find((s) => s.id === params.get("step")) ?? null;
  const problem = runs.problem || flow.problem;
  const first = steps.find((s) => s.id === found.starts[0]);

  // chosen from the list, the panel is far below the row: go to it. On the map it is right underneath.
  useEffect(() => {
    if (toPanel.current && chosen) panel.current?.focus();
    toPanel.current = false;
  }, [chosen]);

  function pick(id: string, focus: boolean) {
    toPanel.current = focus && id !== chosen?.id;
    goStep(id === chosen?.id ? "" : id);
  }
  function show(id: string) {
    setParams((p) => { const n = new URLSearchParams(p); n.set("run", id); return n; });
  }
  const map = { steps, linked, found, chosen: chosen?.id ?? null, all, onAll: () => setAll(true), onPick: pick };
  const names = (ids: string[]) => (ids.length === 0 ? <span className="hint">{linked ? "Nothing" : "Not recorded"}</span>
    : ids.map((id) => <button key={id} type="button" className="text-button" onClick={() => goStep(id)}><code>{id}</code></button>));

  return (
    <div className={list ? "page as-list" : "page"} data-state={problem ? "error" : flow.data || runs.data?.length === 0 ? "ready" : "loading"}>
      <div className="page-head">
        <div>
          <h1>{`Pipeline of ${dataset}`}</h1>
          {flow.data && steps.length > 0 && (first ? (
            <p>
              Broke at <code>{first.label}</code>.{" "}
              {!linked ? "" : found.later.size === 0 ? "No later step is built from it. " : found.later.size === 1 ? "1 later step is built from it. " : `${found.later.size} later steps are built from it. `}
              {first.incident_id && <Link to={incident(first.incident_id)}>Open incident</Link>}
            </p>
          ) : <p>Nothing was flagged in this run.</p>)}
        </div>
        {steps.length > 0 && (
          <div className="page-actions">
            {steps.length > FOLD_OVER && <button type="button" className="button wide-only" aria-pressed={all} onClick={() => setAll(!all)}>{`Show all ${steps.length} steps`}</button>}
            <button type="button" className="button wide-only" aria-pressed={list} onClick={() => setList(!list)}>Show as list</button>
            <div className="field">
              <label htmlFor="flow-run">Run</label>
              <select id="flow-run" className="input" value={run?.run_id ?? ""} onChange={(e) => show(e.target.value)}>
                {runs.data!.map((r, i) => <option key={r.run_id} value={r.run_id}>{label(r, i)}</option>)}
              </select>
            </div>
          </div>
        )}
      </div>
      {demo && runs.data && <DemoControls first={runs.data.length === 0} onRan={(id) => { runs.reload(); show(id); }} />}
      {problem && <p className="problem" role="alert">{problem}</p>}
      {!runs.data && !problem && <p role="status" className="hint">Loading runs…</p>}
      {runs.data?.length === 0 && <p>{demo ? "No runs yet. Run a demo batch above to begin." : `No runs of ${dataset} recorded yet.`}</p>}
      {run && !flow.data && !flow.problem && <p role="status" className="hint">Loading the map…</p>}
      {flow.data && steps.length === 0 && <p>This run recorded no steps.</p>}
      {steps.length > 0 && (
        <>
          {!linked && steps.length > 1 && (
            <p className="hint">
              This run doesn't say which step feeds which, so the steps are shown in the order they ran, with no lines. dbt and Airflow send the
              links by themselves. From Python, set <code>upstream_jobs</code> on each job.
            </p>
          )}
          <PipelineMap {...map} />
          <StepList {...map} col={linked ? columns(steps) : new Map(steps.map((s, i) => [s.id, i]))} />
          {chosen ? (
            <section ref={panel} className="step-panel" tabIndex={-1} aria-labelledby="step-h">
              <div className="step-top">
                <h2 id="step-h"><code>{chosen.label}</code></h2>
                {stateOf(chosen, found.affected)}
                <span className="hint">{work(chosen)}</span>
                <button type="button" className="button button-small" onClick={() => goStep("")}>Close</button>
              </div>
              <dl className="inc-facts">
                <div><dt>Fed by</dt><dd className="step-names">{names(chosen.feeds_from)}</dd></div>
                <div><dt>Feeds</dt><dd className="step-names">{names(found.feeds.get(chosen.id)!)}</dd></div>
                {chosen.incident_id && <div><dt>Problem</dt><dd>{flow.data!.incidents.find((i) => i.id === chosen.incident_id)?.sentence ?? "See the incident."}</dd></div>}
              </dl>
              <p className="step-go">
                <Link className="button" to={{ pathname: "/health", search: about({ step: chosen.id }) }}>Check this step's data</Link>
                {chosen.incident_id && <Link className="button button-primary" to={incident(chosen.incident_id)}>Open incident</Link>}
              </p>
            </section>
          ) : <p className="hint">Choose a step to see what feeds it and what it feeds.</p>}
        </>
      )}
      {runs.data && runs.data.length > 0 && (
        <section aria-labelledby="runs-h">
          <h2 id="runs-h">Runs</h2>
          <table className="stacked" aria-labelledby="runs-h">
            <thead><tr><th scope="col">Run</th><th scope="col">State</th><th scope="col">Broke at</th><th scope="col">Time</th><th scope="col">Incident</th></tr></thead>
            <tbody>
              {runs.data.map((r, i) => (
                <tr key={r.run_id} className={r === run ? "chosen" : undefined}>
                  <th scope="row"><button type="button" className="text-button" aria-pressed={r === run} title={`${formatTime(r.period_end).title}, run ${r.run_id}`} onClick={() => show(r.run_id)}>{label(r, i)}</button></th>
                  <Cell label="State"><StepState severity={r.severity} /></Cell>
                  <Cell label="Broke at" className={r.broke_at ? undefined : "blank"}>{r.broke_at && <code>{r.broke_at}</code>}</Cell>
                  <Cell label="Time">{r.duration_seconds === null ? <span className="hint">Not recorded</span> : duration(r.duration_seconds)}</Cell>
                  <Cell label="Incident" className={r.incident_id ? "wrap" : undefined}>{r.incident_id ? <Link to={incident(r.incident_id)}>{r.sentence}</Link> : <span className="hint">None</span>}</Cell>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
