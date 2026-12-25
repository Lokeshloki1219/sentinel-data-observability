import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { Link, useLocation, useOutletContext, useParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { MetricChart, type Series } from "../charts/MetricChart";
import { DecisionPanel, type Option, type Terms } from "../decide/DecisionPanel";
import { amount, duration, expected, measure } from "../format";
import { eventSentence, personName } from "../events";
import type { ShellContext } from "../shell/Shell";
import { useTitle } from "../shell/Shell";
import { formatTime } from "../time";
import { SEVERITY, SeverityMark, statusLabel } from "./Incidents";
import { Cell, Mark, TableScroll } from "./marks";

type Anomaly = {
  anomaly_id: string; metric: string; check_type?: string; stage: string; observed: unknown; metric_series: Series | null;
  expected?: unknown; deviation?: number | null; severity_hint?: string; detected_at?: string;
};
type Run = {
  period_end: string | null; attempt: number | null; superseded: boolean; source: string; dbt_invocation_id: string | null;
  links: { label: string; url: string }[];
  jobs: { job: string; status: string; started_at: string; duration_seconds: number | null; retries: number; error: string }[];
  checks_total: number;
  checks_not_passing: { test: string; model: string | null; status: string; message: string | null }[];
};
type Detail = {
  incident_id: string; run_id: string; short_id: string; dataset: string; stage: string; status: string; severity: string;
  sentence: string; needs_attention: boolean; report_due_at: string | null;
  report_state: "writing" | "not_configured" | "failed" | "present";
  report: {
    likely_root_cause: string; caused_by: string; confidence: number; evidence: string[];
    differential: { cause: string; likelihood: string; signal: string; fix: string }[];
    suggested_action: { type: string; target: string; rationale: string };
  } | null;
  snoozed_until: string | null;
  anomalies: Anomaly[];
  run?: Run | null;
  related: { incident_id: string; summary: string; outcome: string | null }[];
  no_later_metric: string[];
  outcome: { resolved: boolean; resolved_at: string | null; time_to_resolution_minutes: number | null; resolution_method: string; fix_worked: boolean | null } | null;
  timeline: { at: string; event: string; by: string; note?: string; decision?: string; reason?: string }[];
  rows_lost: boolean; decidable: boolean; decisions: number; can_undo: boolean; executed_action: { type: string; target: string } | null; options: Option[]; targets: string[]; terms: Terms; probe?: boolean;
};

const said = (s: string) => s.charAt(0).toUpperCase() + s.slice(1).replace(/_/g, " ");
/** One line of plain Markdown text: whitespace collapsed, control characters escaped. */
const md = (t: string) => t.replace(/\s+/g, " ").trim().replace(/([\\`*_[\]<>#|~])/g, "\\$1");

/** Task 12's decision strip calls hold() while a decision is open, so the page never redraws under it,
 *  and release() when done: that refetches once if anything was held back. */
const HoldContext = createContext<{ hold: () => void; release: () => void; heldStatus: string | null }>(
  { hold: () => {}, release: () => {}, heldStatus: null });
export const useIncidentHold = () => useContext(HoldContext);

function Time({ iso }: { iso: string }) {
  const t = formatTime(iso);
  return <time dateTime={iso} title={t.title}>{t.text}</time>;
}

export function Incident() {
  const { id = "" } = useParams();
  const { search } = useLocation();
  const { changes, refresh: refreshList } = useOutletContext<ShellContext>();
  const [fetched, setDetail] = useState<Detail | null>(null);
  const [problem, setProblem] = useState("");
  const [note, setNote] = useState("");
  const [heldStatus, setHeldStatus] = useState<string | null>(null); // the status a held-back answer carried
  const h1 = useRef<HTMLHeadingElement>(null);
  const held = useRef(false);
  const missed = useRef(false);
  const loaded = useRef<string | null>(null);
  const seq = useRef(0);
  const shownId = useRef(id);
  const detail = fetched?.incident_id === id ? fetched : null; // never the old incident under the new id

  // The one place the incident is refetched. While held, a refetch waits (the first load never does).
  const refresh = useCallback(async () => {
    if (id !== shownId.current) return; // a refresh for an incident no longer shown
    if (held.current && loaded.current === id) { missed.current = true; return; }
    const mine = ++seq.current; // an older answer never overwrites a newer one
    try {
      const d = await api<Detail>(`/api/incidents/${encodeURIComponent(id)}`);
      if (id !== shownId.current) return;
      // a decision opened while this was on its way: keep what it was made on, fetch again on release
      if (held.current && loaded.current === id) { missed.current = true; setHeldStatus(d.status); return; }
      if (mine === seq.current) { loaded.current = id; setDetail(d); setProblem(""); setHeldStatus(null); }
    } catch (e) {
      if (id === shownId.current && mine === seq.current) setProblem((e as ApiError).error);
    }
  }, [id]);
  const hold = useCallback(() => { held.current = true; }, []);
  const release = useCallback(() => {
    held.current = false;
    if (missed.current) { missed.current = false; void refresh(); }
  }, [refresh]);

  useEffect(() => {
    shownId.current = id; loaded.current = null; held.current = false; missed.current = false; setHeldStatus(null);
    setProblem(""); setNote("");
    void refresh();
  }, [id, refresh]);
  useEffect(() => { h1.current?.focus(); }, [id, detail?.incident_id]); // the headline, now and again once it has text

  const writing = detail?.report_state === "writing";
  useEffect(() => {
    if (writing && changes > 0) void refresh();
  }, [changes, writing, refresh]);

  // the server turns "writing" into "failed" by elapsed time alone: look again when it does
  const due = writing ? detail?.report_due_at : null;
  useEffect(() => {
    if (!due) return;
    const t = setTimeout(() => void refresh(), Math.max(new Date(due).getTime() - Date.now(), 0) + 250);
    return () => clearTimeout(t);
  }, [due, refresh]);

  const until = detail?.status === "snoozed" ? detail.snoozed_until : null;
  useEffect(() => {
    if (!until) return;
    const wait = new Date(until).getTime() - Date.now();
    if (wait > 2 ** 31 - 1) return;
    const t = setTimeout(() => void refresh(), Math.max(wait, 0) + 500);
    return () => clearTimeout(t);
  }, [until, refresh]);

  const title = detail ? detail.sentence : `Incident ${id.slice(0, 8)}`;
  useTitle(title);

  function copy(text: string, done: string) {
    const say = (m: string) => { setNote(""); setTimeout(() => setNote(m), 50); }; // cleared first, so a repeat is read out again
    if (!navigator.clipboard) return say("Sentinel can't copy in this browser. Copy the address from the address bar instead.");
    navigator.clipboard.writeText(text).then(() => say(done), () => say("Sentinel can't copy in this browser. Copy the address from the address bar instead."));
  }
  const link = `${location.origin}/incidents/${encodeURIComponent(id)}`;
  function summary(d: Detail) {
    return [`**${md(d.sentence)}**`, "", `- Severity: ${md(SEVERITY[d.severity] ?? d.severity)}`, `- Step: ${md(d.stage)}`,
      `- Diagnosis: ${md(d.report?.likely_root_cause ?? "No report yet")}`, `- Link: ${link}`].join("\n");
  }

  const charts = (detail?.anomalies ?? []).filter((a) => a.metric_series);

  return (
    <HoldContext.Provider value={{ hold, release, heldStatus }}>
    <div className="page incident" data-state={problem ? "error" : detail ? "ready" : "loading"}>
      <div className="inc-head">
        <div className="inc-top">
          {detail && <SeverityMark severity={detail.severity} />}
          {detail && <span className="inc-status">{statusLabel(detail.status, detail.needs_attention)}</span>}
          <span className="inc-actions">
            <button type="button" className="button button-small" onClick={() => copy(link, "Link copied.")}>Copy link</button>
            {detail && <button type="button" className="button button-small" onClick={() => copy(summary(detail), "Summary copied.")}>Copy summary</button>}
          </span>
        </div>
        <h1 ref={h1} tabIndex={-1}>{title}</h1>
        {detail ? <Facts d={detail} /> : <code className="inc-id">{id.slice(0, 8)}</code>}
      </div>
      <p role="status" className="hint">{note}</p>
      {problem && <p className="problem">{problem}</p>}
      {detail && (
        <>
          <Cause d={detail} />
          <div data-slot="decision"><DecisionPanel key={detail.incident_id} incident={detail} onChanged={() => void refresh().then(refreshList)} /></div>
          <div className="chart-block">
            {charts.length === 0 ? <p className="hint">This check has no numbers per run to chart.</p> : <Evidence charts={charts} />}
          </div>
          <p className="inc-go">
            <Link className="button" to={{ pathname: "/health", search: `?${new URLSearchParams({ dataset: detail.dataset, step: detail.stage })}` }}>Check this step's data</Link>
            <Link className="button" to={{ pathname: "/flow", search: `?${new URLSearchParams({ dataset: detail.dataset, run: detail.run_id, step: detail.stage })}` }}>See it on the pipeline</Link>
          </p>
          {detail.no_later_metric.length > 0 && (
            <p className="inc-warn">{`No later run reported this metric: ${detail.no_later_metric.join(", ")}. The incident stays open until one does.`}</p>
          )}
          <Report d={detail} />
          {detail.outcome && (
            <section aria-label="Outcome" className="panel">
              <h2>Outcome</h2>
              <p>
                {detail.outcome.resolved ? "Resolved" : "Not resolved"}
                {detail.outcome.resolved_at && <> at <Time iso={detail.outcome.resolved_at} /></>}
                {detail.outcome.time_to_resolution_minutes !== null && `, after ${Math.round(detail.outcome.time_to_resolution_minutes)} min`}
                {`, by ${detail.outcome.resolution_method.replace(/_/g, " ")}`}.
                {detail.outcome.fix_worked !== null && (detail.outcome.fix_worked ? " The fix worked." : " The fix did not work.")}
              </p>
            </section>
          )}
          <section aria-labelledby="inc-timeline">
            <h2 id="inc-timeline">Timeline</h2>
            <ol className="timeline" aria-label="Timeline">
              {detail.timeline.map((e, i) => (
                <li key={i}><Time iso={e.at} /> <strong>{eventSentence(e.event, e)}</strong>{e.event === "resurfaced" ? "" : ` by ${personName(e.by)}`}{e.note && `: "${e.note}"`}</li>
              ))}
            </ol>
          </section>
          <Signals anomalies={detail.anomalies} />
          {detail.run && <RunDetails run={detail.run} />}
          {detail.related.length > 0 && (
            <section aria-labelledby="inc-related">
              <h2 id="inc-related">Seen before</h2>
              <ul>
                {detail.related.map((r) => (
                  <li key={r.incident_id}>
                    <Link to={{ pathname: `/incidents/${r.incident_id}`, search }}>{r.incident_id.slice(0, 8)}</Link>
                    {`: ${r.summary}`}{r.outcome && ` (${r.outcome})`}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
    </HoldContext.Provider>
  );
}

/** A measured or expected value as text; a value below 1 keeps four figures, so a small rate is not shown as 0. */
function show(v: unknown): string {
  if (v === null || v === undefined) return "none";
  if (typeof v === "number") return Number.isInteger(v) ? v.toLocaleString("en-US") : v.toLocaleString("en-US", Math.abs(v) < 1 ? { maximumSignificantDigits: 4 } : { maximumFractionDigits: 3 });
  if (Array.isArray(v)) return v.map(show).join(", ");
  if (typeof v === "object") {
    const all = Object.entries(v);
    if (all.length > 3 && all.every(([, x]) => typeof x === "number" && x >= 0 && x <= 1)) // shares of categories: a page of them says nothing
      return `${all.sort((a, b) => b[1] - a[1]).slice(0, 3).map(([k, x]) => `${k === "__other__" ? "all others" : k} ${amount("null_rate", x)}`).join(", ")} (+${all.length - 3} more)`;
    return all.map(([k, x]) => `${k}: ${show(x)}`).join(", ");
  }
  return String(v);
}

/** What was measured, and what it should have been: in the measure's own unit when it is a number. */
const observed = (a: Anomaly) => (typeof a.observed === "number" ? amount(a.metric, a.observed) : show(a.observed));
function wanted(a: Anomaly): string {
  const e = a.expected as { min?: number | null; max?: number | null } | null | undefined;
  if (a.metric_series?.band) return expected(a.metric, a.metric_series.band);
  if (typeof e === "number") return amount(a.metric, e);
  if (e && typeof e === "object" && ("min" in e || "max" in e)) return expected(a.metric, { low: e.min ?? null, high: e.max ?? null });
  return show(e);
}

/** Every problem in the incident, also those with no number per run to chart (schema, jobs, tests). */
function Signals({ anomalies }: { anomalies: Anomaly[] }) {
  if (anomalies.length === 0 || (anomalies.length === 1 && anomalies[0].metric_series)) return null; // the facts and the chart say it all
  return (
    <section aria-labelledby="inc-signals">
      <h2 id="inc-signals">{anomalies.length === 1 ? "The problem found" : `All ${anomalies.length} problems found`}</h2>
      <TableScroll label="Problems in this incident"><table className="stacked">
        <thead><tr><th scope="col">Problem</th><th scope="col">Step</th><th scope="col">Found</th><th scope="col">Expected</th><th scope="col">Deviation</th><th scope="col">Severity</th><th scope="col">Detected</th></tr></thead>
        <tbody>
          {anomalies.map((a) => (
            <tr key={a.anomaly_id}>
              <th scope="row">{measure(a.metric)}</th><Cell label="Step"><code>{a.stage}</code></Cell>
              <Cell label="Found">{observed(a)}</Cell><Cell label="Expected">{wanted(a)}</Cell>
              <Cell label="Deviation" className={typeof a.deviation === "number" ? undefined : "blank"}>{typeof a.deviation === "number" && show(a.deviation)}</Cell>
              <Cell label="Severity">{a.severity_hint && <SeverityMark severity={a.severity_hint} />}</Cell>
              <Cell label="Detected">{a.detected_at && <Time iso={a.detected_at} />}</Cell>
            </tr>
          ))}
        </tbody>
      </table></TableScroll>
    </section>
  );
}

const jobKind = (status: string) => (status === "success" ? "ok" : status.endsWith("failed") ? "bad" : "warn");
const SOURCE: Record<string, string> = { airflow: "Recorded from Airflow.", dbt: "Recorded from dbt.", demo: "From the built-in demo.", sample: "From a public sample." };

/** The run the incident is about: its period and attempt, the way to Airflow, its jobs and its failing tests. */
function RunDetails({ run }: { run: Run }) {
  const bad = run.checks_not_passing;
  const jobs = run.jobs.length, stopped = run.jobs.filter((j) => j.status !== "success").length;
  const errors = run.jobs.some((j) => j.error);
  return (
    <section aria-labelledby="inc-run">
      <h2 id="inc-run">Run</h2>
      <p>
        {run.period_end && <>Period ends <Time iso={run.period_end} />. </>}
        {run.attempt !== null && `Attempt ${run.attempt}${run.superseded ? ", replaced by a later one" : ""}. `}
        {SOURCE[run.source] ?? (run.source === "unknown" ? "" : `Recorded from ${run.source}.`)}
        {run.dbt_invocation_id && <> dbt build <code>{run.dbt_invocation_id}</code>.</>}
      </p>
      {run.links.length > 0 && (
        <ul className="plain">
          {run.links.map((l) => <li key={l.url}><a href={l.url} target="_blank" rel="noreferrer">{`${l.label} (new tab)`}</a></li>)}
        </ul>
      )}
      {jobs > 0 && (
        <details className="run-jobs" open={stopped > 0}>
          <summary>{stopped > 0 ? `${stopped} of ${jobs} ${jobs === 1 ? "job" : "jobs"} did not succeed` : jobs === 1 ? "The one job succeeded" : `All ${jobs} jobs succeeded`}</summary>
          <TableScroll label="Jobs in this run"><table className="stacked">
            <thead><tr><th scope="col">Job</th><th scope="col">State</th><th scope="col">Started</th><th scope="col">Time</th><th scope="col">Retries</th>{errors && <th scope="col">Error</th>}</tr></thead>
            <tbody>
              {run.jobs.map((j) => (
                <tr key={j.job}>
                  <th scope="row"><code>{j.job}</code></th><Cell label="State"><Mark kind={jobKind(j.status)}>{said(j.status)}</Mark></Cell>
                  <Cell label="Started"><Time iso={j.started_at} /></Cell><Cell label="Time" className={j.duration_seconds === null ? "blank" : undefined}>{j.duration_seconds !== null && duration(j.duration_seconds)}</Cell>
                  <Cell label="Retries">{j.retries}</Cell>
                  {errors && <Cell label="Error" className={j.error ? undefined : "blank"}>{j.error}</Cell>}
                </tr>
              ))}
            </tbody>
          </table></TableScroll>
        </details>
      )}
      {bad.length > 0 && (
        <>
          <h3>{`Tests not passing (${bad.length} of ${run.checks_total})`}</h3>
          <TableScroll label="Tests not passing in this run"><table className="stacked">
            <thead><tr><th scope="col">Test</th><th scope="col">Step</th><th scope="col">State</th><th scope="col">Message</th></tr></thead>
            <tbody>
              {bad.map((c, i) => (
                <tr key={`${i}-${c.test}`}>
                  <th scope="row"><code>{c.test}</code></th><Cell label="Step" className={c.model ? undefined : "blank"}>{c.model && <code>{c.model}</code>}</Cell>
                  <Cell label="State"><Mark kind={c.status === "warn" ? "warn" : "bad"}>{said(c.status)}</Mark></Cell><Cell label="Message" className={c.message ? undefined : "blank"}>{c.message}</Cell>
                </tr>
              ))}
            </tbody>
          </table></TableScroll>
        </>
      )}
      {bad.length === 0 && run.checks_total > 0 && (
        <p>{run.checks_total === 1 ? "The one test in this run passed." : `All ${run.checks_total} tests in this run passed.`}</p>
      )}
    </section>
  );
}

/** What broke, where, since when and how far: the facts an on-call reader needs before the charts. */
function Facts({ d }: { d: Detail }) {
  const first = d.anomalies[0];
  const band = first?.metric_series?.band;
  const seen = first && (typeof first.observed === "number" ? amount(first.metric, first.observed) : first.check_type === "operational" ? "" : show(first.observed));
  const stages = new Set(d.anomalies.map((a) => a.stage)).size;
  const since = d.timeline[0]?.at;
  return (
    <dl className="inc-facts">
      {first && <div><dt>What broke</dt><dd>{`${measure(first.metric)} ${seen}${band ? `, expected ${expected(first.metric, band)}` : ""}`.trim()}</dd></div>}
      <div><dt>Dataset</dt><dd>{d.dataset}</dd></div>
      <div><dt>{stages > 1 ? "Started at" : "Step"}</dt><dd><code>{d.stage}</code></dd></div>
      {stages > 1 && <div><dt>Reached</dt><dd>{`${stages - 1} more ${stages === 2 ? "step" : "steps"}`}</dd></div>}
      {since && <div><dt>Since</dt><dd><Time iso={since} /></dd></div>}
      <div><dt>Incident</dt><dd><code className="inc-id">{d.short_id}</code></dd></div>
    </dl>
  );
}

/** One chart at a time; a strip of stages picks which, so the same drop is not drawn four times over. */
function Evidence({ charts }: { charts: Anomaly[] }) {
  const [pick, setPick] = useState(0);
  const shown = charts[Math.min(pick, charts.length - 1)];
  const oneMetric = new Set(charts.map((a) => a.metric)).size === 1;
  const label = (a: Anomaly) => (oneMetric ? a.stage : `${measure(a.metric)}, ${a.stage}`);
  return (
    <>
      {charts.length > 1 && (
        <div role="group" aria-label="Charts" className="stage-strip">
          {charts.map((a, i) => (
            <button key={a.anomaly_id} type="button" className="stage-pick" aria-pressed={a === shown} onClick={() => setPick(i)}>
              {label(a)}
            </button>
          ))}
        </div>
      )}
      <MetricChart key={shown.anomaly_id} title={`${measure(shown.metric)}, ${shown.stage}`} series={shown.metric_series!} write={(v) => amount(shown.metric, v)} />
    </>
  );
}

/** The likely cause, above the decision it informs. Without a report, why there is none. */
function Cause({ d }: { d: Detail }) {
  return (
    <section aria-labelledby="inc-cause">
      <h2 id="inc-cause">Likely cause</h2>
      {d.report_state === "present" && d.report ? (
        <>
          <p className="inc-cause">{d.report.likely_root_cause}</p>
          <p className="hint"><span>{said(d.report.caused_by)}</span>{`, ${Math.round(d.report.confidence * 100)}% confident`}</p>
        </>
      ) : d.report_state === "writing" ? <p>The report is being written. This page updates when it is ready.</p>
        : d.report_state === "not_configured" ? <p>No AI provider is set up, so no report is written. <Link to="/settings/ai">Set one up in AI settings</Link>.</p>
        : <p>No report was written for this incident. You can still decide from the numbers. If you never get reports, see <Link to="/settings/ai">AI settings</Link>.</p>}
    </section>
  );
}

/** The rest of the report, below the charts. */
function Report({ d }: { d: Detail }) {
  if (d.report_state !== "present" || !d.report) return null;
  const { evidence, differential, suggested_action } = d.report;
  return (
    <>
      {evidence.length > 0 && (
        <section aria-labelledby="inc-evidence">
          <h2 id="inc-evidence">Evidence</h2>
          <ul>{evidence.map((e, i) => <li key={`${i}-${e}`}>{e}</li>)}</ul>
        </section>
      )}
      {(differential.length > 0 || suggested_action.rationale) && (
        <section aria-labelledby="inc-check">
          <h2 id="inc-check">What to check</h2>
          {differential.length > 0 && (
            <ol>
              {differential.map((c, i) => (
                <li key={`${i}-${c.cause}`}>
                  <strong>{c.cause}</strong>{` (${c.likelihood} likelihood)`}
                  {c.signal && <><br /><span className="hint">{`Check: ${c.signal}`}</span></>}
                  {c.fix && <><br /><span className="hint">{`Fix: ${c.fix}`}</span></>}
                </li>
              ))}
            </ol>
          )}
          {suggested_action.rationale && <p>{`Why this action: ${suggested_action.rationale}`}</p>}
        </section>
      )}
    </>
  );
}
