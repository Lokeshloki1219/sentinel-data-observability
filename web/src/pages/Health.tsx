import { useState } from "react";
import { Link } from "react-router-dom";
import { MetricChart, type Point } from "../charts/MetricChart";
import { Spark } from "../charts/Spark";
import { amount, type Band, expected, measure } from "../format";
import { useTitle } from "../shell/Shell";
import { formatTime, when } from "../time";
import { ContractPanel } from "./ContractPanel";
import { SEVERITY, SeverityMark } from "./Incidents";
import { Cell, Mark, StepState } from "./marks";
import { Overview } from "./Overview";
import { usePageDataset, useRead } from "./useRead";

type Measure = {
  metric: string; value: number | null; state: "outside" | "learning" | "ok" | "none"; severity: string | null; incident_id: string | null;
  points: Point[]; band: Band | null; anomaly: { run_id: string; value: unknown } | null; forming: { have: number; need: number } | null;
};
type Step = { id: string; kind: string; severity: string | null; handled: boolean; incident_id: string | null };
type Test = { test: string; model: string | null; pass: number; warn: number; fail: number; error: number; last_failure: string };
type Reply = { stage: string | null; steps: Step[]; measures: Measure[]; tests: Test[]; test_runs: number };

const TABS = 9; // more steps than this are chosen from a list

/** Every attempt is a point, so a repeated run id gets a number to stay unique. */
function series(m: Measure) {
  const seen = new Map<string, number>();
  const points = m.points.map((p) => {
    const n = (seen.get(p.run_id) ?? 0) + 1;
    seen.set(p.run_id, n);
    return n === 1 ? p : { ...p, run_id: `${p.run_id} (${n})` };
  });
  return { points, band: m.band, forming: m.forming, anomaly: m.anomaly && { ...m.anomaly, run_id: points.at(-1)!.run_id } };
}

function Chart({ m, step }: { m: Measure; step: string }) {
  return <MetricChart title={`${measure(m.metric)}, ${step}`} series={series(m)} write={(v) => amount(m.metric, v)} />;
}

/** One measure in a row; the row opens to its chart. */
function MeasureRow({ m, step }: { m: Measure; step: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <tr>
        <th scope="row">
          <button type="button" className="expander" aria-expanded={open} onClick={() => setOpen(!open)}>
            <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M5 3l6 5-6 5" fill="none" stroke="currentColor" strokeWidth="2" /></svg>
            {measure(m.metric)}
          </button>
        </th>
        <Cell label="Latest">{amount(m.metric, m.value)}</Cell>
        <Cell label="Expected">{m.state === "learning" ? <span className="hint">{`Learning, ${m.forming!.have} of ${m.forming!.need} runs`}</span> : expected(m.metric, m.band)}</Cell>
        <td className="spark-cell"><Spark values={m.points.map((p) => p.value)} band={m.band} /></td>
        <Cell label="State">{m.state === "ok" ? <Mark kind="ok">OK</Mark> : <span className="hint">{m.state === "learning" ? "Learning" : "Not checked"}</span>}</Cell>
      </tr>
      {open && <tr><td colSpan={5} className="full"><Chart m={m} step={step} /></td></tr>}
    </>
  );
}

export function Health() {
  const { dataset, changes, params } = usePageDataset();
  useTitle(dataset ? `Data in ${dataset}` : "Data");
  return dataset ? <DatasetData key={dataset} dataset={dataset} changes={changes} step={params.get("step") ?? ""} /> : <Overview page="data" changes={changes} />;
}

function DatasetData({ dataset, changes, step }: { dataset: string; changes: number; step: string }) {
  const { goStep } = usePageDataset();
  const { data, problem } = useRead<Reply>(`/api/health?${new URLSearchParams({ dataset, ...(step ? { stage: step } : {}) })}`, changes);
  const here = data?.stage ?? "";
  const steps = data?.steps ?? [];
  const measures = data?.measures ?? [];
  const outside = measures.filter((m) => m.state === "outside"), rest = measures.filter((m) => m.state !== "outside");
  const now = steps.find((s) => s.id === here);
  // a changed column or a failed test has no number per run, so no chart above says it
  const other = now?.severity && !now.handled && now.incident_id && !outside.some((m) => m.incident_id === now.incident_id) ? now : null;
  const learning = measures.some((m) => m.state === "learning");
  const runs = Math.max(0, ...measures.map((m) => m.points.length));
  const last = measures[0]?.points.at(-1)?.at;
  const at = <code>{here}</code>;
  const bare = data && steps.length === 0 && measures.length === 0 && data.tests.length === 0;
  const named = (s: Step) => `${s.id}${s.severity ? `, ${(SEVERITY[s.severity] ?? s.severity).toLowerCase()}${s.handled ? ", handled" : ""}` : ""}`;

  return (
    <div className="page" data-state={problem ? "error" : data ? "ready" : "loading"}>
      <div className="page-head">
        <div>
          <h1>{`Data in ${dataset}`}</h1>
          {last && (
            <p className="hint">
              <time dateTime={last} title={formatTime(last).title}>{`Last run ${when(last)}.`}</time>{" "}
              {outside.length ? <>{`${outside.length} of ${measures.length} measures at `}{at}{outside.length === 1 ? " is outside its range." : " are outside their range."}</>
                : learning ? "Learning what is normal. Contract limits already apply." : <>Every checked measure at {at} is inside its range.</>}
            </p>
          )}
        </div>
        {here && <Link className="button" to={{ pathname: "/flow", search: `?${new URLSearchParams({ dataset, step: here })}` }}>See the pipeline</Link>}
      </div>
      {problem && <p className="problem" role="alert">{problem}</p>}
      {!data && !problem && <p role="status" className="hint">Loading the data…</p>}
      {bare && <p>{`No runs of ${dataset} recorded yet.`}</p>}
      {steps.length > 0 && (
        <>
          {steps.length <= TABS && (
            <nav className="step-tabs" aria-label="Steps">
              {steps.map((s) => (
                <Link key={s.id} to={{ search: `?${new URLSearchParams({ dataset, step: s.id })}` }} replace aria-current={s.id === here ? "page" : undefined}>
                  {s.severity && !s.handled && <span className="tab-mark"><SeverityMark severity={s.severity} /></span>}{s.id}
                </Link>
              ))}
            </nav>
          )}
          <div className={steps.length <= TABS ? "field step-pick narrow-only" : "field step-pick"}>
            <label htmlFor="data-step">Step</label>
            <select id="data-step" className="input" value={here} onChange={(e) => goStep(e.target.value)}>
              {steps.map((s) => <option key={s.id} value={s.id}>{named(s)}</option>)}
            </select>
          </div>
        </>
      )}
      {outside.map((m) => (
        <section key={m.metric} className="outside" aria-label={`${measure(m.metric)}, outside its range`}>
          <div className="page-head">
            <p className="outside-line"><StepState severity={m.severity} /> <strong>{measure(m.metric)}</strong> {`${amount(m.metric, m.value)}, expected ${expected(m.metric, m.band)}`}</p>
            <Link className="button button-primary" to={{ pathname: `/incidents/${encodeURIComponent(m.incident_id!)}`, search: `?${new URLSearchParams({ dataset })}` }}>Open incident</Link>
          </div>
          <Chart m={m} step={here} />
        </section>
      ))}
      {other && (
        <section className="outside" aria-label="Another problem at this step">
          <div className="page-head">
            <p className="outside-line"><StepState severity={other.severity} /> <strong>{outside.length ? "This step has another problem" : "This step has a problem"}</strong> {"that is not one of the measures below."}</p>
            <Link className="button button-primary" to={{ pathname: `/incidents/${encodeURIComponent(other.incident_id!)}`, search: `?${new URLSearchParams({ dataset })}` }}>Open incident</Link>
          </div>
        </section>
      )}
      {data && !bare && (
        <div className="data-cols">
          <div>
            <section aria-labelledby="d-rest">
              <h2 id="d-rest">{outside.length ? "Everything else" : "Measures"}</h2>
              {rest.length === 0 ? <p>{outside.length ? "Nothing else is measured at this step." : "No measures recorded at this step yet."}</p> : (
                <table className="stacked" aria-labelledby="d-rest">
                  <thead><tr><th scope="col">Measure</th><th scope="col">Latest</th><th scope="col">Expected</th><th scope="col">{`Last ${runs} runs`}</th><th scope="col">State</th></tr></thead>
                  <tbody>{rest.map((m) => <MeasureRow key={`${here}/${m.metric}`} m={m} step={here} />)}</tbody>
                </table>
              )}
            </section>
            <section aria-labelledby="d-tests">
              <h2 id="d-tests">Your own tests</h2>
              {data.tests.length === 0 ? <p className="hint">None recorded. Sentinel records dbt tests by itself; from Python, pass <code>checks</code>.</p> : (
                <>
                  <p className="hint">{`Results over the last ${data.test_runs} ${data.test_runs === 1 ? "run" : "runs"}.`}</p>
                  <table className="stacked" aria-labelledby="d-tests">
                    <thead><tr><th scope="col">Test</th><th scope="col">Step</th><th scope="col">Passed</th><th scope="col">Warned</th><th scope="col">Failed</th><th scope="col">Last problem</th></tr></thead>
                    <tbody>
                      {data.tests.map((t) => (
                        <tr key={`${t.model}/${t.test}`}>
                          <th scope="row"><code>{t.test}</code></th><Cell label="Step">{t.model ? <code>{t.model}</code> : ""}</Cell><Cell label="Passed">{t.pass}</Cell>
                          <Cell label="Warned">{t.warn}</Cell><Cell label="Failed">{t.fail + t.error}</Cell><Cell label="Last problem" className={t.last_failure ? undefined : "blank"}>{t.last_failure}</Cell>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              )}
            </section>
          </div>
          <ContractPanel dataset={dataset} changes={changes} />
        </div>
      )}
    </div>
  );
}
