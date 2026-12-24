import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useOutletContext, useParams, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { lastSeen } from "../lastSeen";
import { useTitle } from "../shell/Shell";
import type { Dataset, ShellContext } from "../shell/Shell";
import { ago, clock, formatTime } from "../time";
import { ContractPanel } from "./ContractPanel";

type Row = {
  id: string; short_id: string; dataset: string; severity: string; stage: string; status: string;
  headline: string; sentence?: string; needs_attention?: boolean; created_at: string; detected_at: string;
  last_decision: { decision: string; by: string | null } | null;
  resurfaced_at?: string | null; // an expired snooze brought it back
};
type Reply = {
  rows: Row[];
  header: { needs_attention: number; critical: number; confirming: number; runs: number; audit_intact: boolean };
  elsewhere: number;
  truncated: boolean;
  kept?: Row | null; // the selected incident, when it is no longer in this view
};

const VIEWS = [["attention", "Needs attention"], ["confirming", "Confirming"], ["snoozed", "Snoozed"], ["closed", "Closed"], ["all", "All"]] as const;
export const STATUS: Record<string, string> = {
  open: "Open", awaiting_approval: "Awaiting approval", acted: "Fixed, confirming", resolved: "Resolved",
  suppressed: "Suppressed", acknowledged_manual: "Fixed by hand", snoozed: "Snoozed", rejected: "Rejected",
  report_invalid: "Report invalid",
};
/** A snooze that ran out is still "snoozed" in the store but needs attention again. */
export const statusLabel = (status: string, needsAttention?: boolean) =>
  status === "snoozed" && needsAttention ? "Open, came back" : STATUS[status] ?? status;
export const SEVERITY: Record<string, string> = { critical: "Critical", high: "High", medium: "Medium", low: "Low" };
const SHAPE: Record<string, string> = { // one silhouette each, so the grade reads without colour
  critical: "5,1 11,1 15,5 15,11 11,15 5,15 1,11 1,5",
  high: "8,1.5 15,14 1,14",
  medium: "8,1 15,8 8,15 1,8",
};
const VISIT_KEY = "sentinel-visit-baseline";
const SCROLL_KEY = "sentinel-list-scroll";

export function SeverityMark({ severity }: { severity: string }) {
  return (
    <span className={`sev sev-${severity}`}>
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
        {SHAPE[severity] ? <polygon points={SHAPE[severity]} /> : <circle cx="8" cy="8" r="6.25" fill="none" />}
      </svg>
      {SEVERITY[severity] ?? severity}
    </span>
  );
}

/** Rows created or resurfaced after this visit began are marked; the first visit marks nothing. */
function useBaseline(): Date | null {
  const [baseline] = useState(() => {
    try {
      const kept = sessionStorage.getItem(VISIT_KEY);
      if (kept !== null) return kept ? new Date(kept) : null;
    } catch {
      // no session storage: this render's baseline is all there is
    }
    const before = lastSeen.get();
    try {
      sessionStorage.setItem(VISIT_KEY, before?.toISOString() ?? "");
    } catch {
      // ignore
    }
    lastSeen.mark(new Date());
    return before;
  });
  return baseline;
}

/** The pane that scrolls: the list pane on wide screens, the page below 64rem. */
function scroller(el: HTMLElement | null) {
  const pane = el?.closest<HTMLElement>(".split-list");
  if (pane && /auto|scroll/.test(getComputedStyle(pane).overflowY)) {
    return { top: () => pane.scrollTop, to: (y: number) => { pane.scrollTop = y; } };
  }
  return { top: () => window.scrollY, to: (y: number) => window.scrollTo(0, y) };
}

function lastRun(datasets: Dataset[], dataset: string): Dataset | undefined {
  const pool = dataset ? datasets.filter((d) => d.dataset === dataset) : datasets;
  return [...pool].sort((a, b) => b.last_run_at.localeCompare(a.last_run_at))[0];
}

export function Incidents() {
  const { id } = useParams();
  const { search } = useLocation();
  const [params, setParams] = useSearchParams();
  const { changes } = useOutletContext<ShellContext>();
  const dataset = params.get("dataset") ?? "";
  const view = VIEWS.some(([v]) => v === params.get("view")) ? params.get("view")! : "attention";
  const q = params.get("q") ?? "";
  const severity = params.get("severity") ?? "";
  useTitle(id ? null : "Incidents");

  const baseline = useBaseline();
  const [rows, setRows] = useState<Row[] | null>(null); // what is on screen
  const [latest, setLatest] = useState<Row[]>([]); // what the server last sent
  const [reply, setReply] = useState<Reply | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [problem, setProblem] = useState("");
  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  const appliedFor = useRef("");
  const listRef = useRef<HTMLUListElement>(null);
  const queryKey = `${dataset}|${view}|${severity}|${q}`;

  useEffect(() => {
    // a new question: nothing from the old one stays on screen while this one is asked
    setRows(null);
    setLatest([]);
    setReply(null);
    setProblem("");
  }, [queryKey]);

  useEffect(() => {
    let live = true;
    const query = new URLSearchParams({ view });
    if (dataset) query.set("dataset", dataset);
    if (severity) query.set("severity", severity);
    if (q) query.set("q", q);
    if (id && appliedFor.current === queryKey) query.set("keep", id); // a refresh: the selected row stays on screen
    api<Reply>(`/api/incidents?${query}`).then((r) => {
      if (!live) return;
      setProblem("");
      setReply(r);
      setLatest(r.rows);
      const shown = rowsRef.current;
      if (shown === null || appliedFor.current !== queryKey) {
        setRows(r.rows); // a new question: start over
      } else {
        // the same question: rows already on screen keep their place and take the new data; none are added
        const fresh = new Map(r.rows.map((x) => [x.id, x]));
        const held = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>("li[data-id]")?.dataset.id;
        if (r.kept) fresh.set(r.kept.id, r.kept);
        setRows(shown.filter((x) => fresh.has(x.id) || x.id === id || x.id === held).map((x) => fresh.get(x.id) ?? x));
      }
      appliedFor.current = queryKey;
    }, (e: ApiError) => live && setProblem(e.error));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the selected id only matters to the merge, not to what is asked
  }, [queryKey, changes]);

  useEffect(() => {
    api<Dataset[]>("/api/datasets").then(setDatasets, () => {});
  }, [changes]);

  // Back to the list (below 64rem the list was hidden): the same place
  useEffect(() => {
    if (rows === null || id !== undefined) return;
    try {
      const saved = JSON.parse(sessionStorage.getItem(SCROLL_KEY) ?? "null") as { search: string; top: number } | null;
      if (saved && saved.search === search) scroller(listRef.current).to(saved.top);
      sessionStorage.removeItem(SCROLL_KEY);
    } catch {
      // no saved place
    }
  }, [rows === null, id]); // eslint-disable-line react-hooks/exhaustive-deps

  function remember() {
    try {
      sessionStorage.setItem(SCROLL_KEY, JSON.stringify({ search, top: scroller(listRef.current).top() }));
    } catch {
      // the list starts at the top next time
    }
  }

  function change(key: string, value: string) {
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      if (value && !(key === "view" && value === "attention")) next.set(key, value);
      else next.delete(key);
      return next;
    }, { replace: true }); // filters are not history steps
  }

  // the box keeps what was typed; the URL (and so the request) follows 250 ms after the last key
  const [text, setText] = useState(q);
  const typing = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  function type(value: string) {
    setText(value);
    clearTimeout(typing.current);
    typing.current = setTimeout(() => { typing.current = undefined; change("q", value); }, 250);
  }
  useEffect(() => { if (typing.current === undefined) setText(q); }, [q]); // Back or a link changed it
  useEffect(() => () => clearTimeout(typing.current), []);

  const focusAfter = useRef<string | null>(null);
  useEffect(() => {
    const target = focusAfter.current;
    focusAfter.current = null;
    if (target === null) return;
    [...(listRef.current?.querySelectorAll<HTMLElement>("li[data-id]") ?? [])]
      .find((li) => li.dataset.id === target)?.querySelector("a")?.focus();
  }, [rows]);

  const shown = rows ?? [];
  const known = new Set(shown.map((r) => r.id));
  const waiting = latest.filter((r) => !known.has(r.id)).length;
  const run = lastRun(datasets, dataset);
  const h = reply?.header;

  function mark(r: Row): string | null {
    if (!baseline) return null;
    if (r.resurfaced_at && new Date(r.resurfaced_at) > baseline) return "Came back";
    return new Date(r.detected_at) > baseline ? "New" : null;
  }

  function empty() {
    if (q) return <p>{`Nothing matches “${q}”.`}</p>;
    if (severity) return <p>{`No incidents of ${(SEVERITY[severity] ?? severity).toLowerCase()} severity in this view.`}</p>;
    if (view === "confirming") return <p>No fixes are waiting on clean runs.</p>;
    if (view === "snoozed") return <p>No incidents are snoozed.</p>;
    if (view === "closed") return <p>No closed incidents yet.</p>;
    if (reply?.header.runs === 0) {
      return (
        <>
          <p>No runs observed yet.</p>
          <p>
            Record one by calling <code>observe_run</code> from your pipeline, or run{" "}
            <code>sentinel observe-dbt</code> after a dbt build.
          </p>
        </>
      );
    }
    if (view === "all") return <p>No incidents yet.</p>;
    if (!run) return null; // the datasets are still on their way
    const at = new Date(run.last_run_at);
    return <p title={formatTime(run.last_run_at).title}>{`No open incidents. Last run: ${run.dataset}, ${clock(at)}, ${ago(run.last_run_at)}.`}</p>;
  }

  const Heading = id ? "h2" : "h1";
  return (
    <div className="list">
      <Heading className="list-title">Incidents</Heading>
      {problem && <p className="problem" role="alert">{problem}</p>}
      <div className="list-tools">
        <div role="group" aria-label="View" className="list-views">
          {VIEWS.map(([v, label]) => (
            <button key={v} type="button" className="button" aria-pressed={view === v} onClick={() => change("view", v)}>
              {label}
            </button>
          ))}
        </div>
        <select className="input" aria-label="Severity" value={severity} onChange={(e) => change("severity", e.target.value)}>
          <option value="">Any severity</option>
          {Object.entries(SEVERITY).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
        </select>
        <input
          type="search" className="input" aria-label="Search incidents" placeholder="Search by stage, metric, run or id"
          value={text} onChange={(e) => type(e.target.value)}
        />
      </div>
      {h && (
        <div role="group" aria-label="Figures"><dl className="figures">
          <div><dt>Needs attention</dt><dd className="num">{h.needs_attention}</dd></div>
          <div><dt>Critical</dt><dd className="num">{h.critical}</dd></div>
          <div><dt>Confirming</dt><dd className="num">{h.confirming}</dd></div>
          <div><dt>Runs</dt><dd className="num">{h.runs}</dd></div>
          <div><dt>Audit</dt><dd>{h.audit_intact ? "Intact" : "Broken"}</dd></div>
        </dl></div>
      )}
      {reply && reply.elsewhere > 0 && <p className="hint">{reply.elsewhere} need attention in other datasets.</p>}
      {dataset && <ContractPanel dataset={dataset} changes={changes} />}
      {reply && view === "closed" && reply.truncated && (
        <p className="hint">Showing the newest 500 closed incidents. Search by id finds older ones.</p>
      )}
      {reply && view === "all" && reply.truncated && (
        <p className="hint">Showing the newest 500 incidents and every open one. Search by id finds older ones.</p>
      )}
      {rows !== null && (
        <div className="list-count">
          <span>{shown.length === 1 ? "1 incident" : `${shown.length} incidents`}</span>
          {waiting > 0 && (
            <button type="button" className="button" onClick={() => {
              focusAfter.current = latest.find((r) => !known.has(r.id))?.id ?? id ?? null;
              setRows(latest);
            }}>
              {waiting} new: show
            </button>
          )}
        </div>
      )}
      <p className="visually-hidden" aria-live="polite">
        {rows === null ? "" : `${shown.length === 1 ? "1 incident" : `${shown.length} incidents`} shown${waiting > 0 ? `, ${waiting} new` : ""}`}
      </p>
      {rows !== null && shown.length === 0 && empty()}
      <ul className="rows" ref={listRef} tabIndex={-1}>
        {shown.map((r) => {
          const m = mark(r);
          return (
            <li key={r.id} data-id={r.id}>
              <Link
                to={{ pathname: `/incidents/${encodeURIComponent(r.id)}`, search }}
                aria-current={r.id === id ? "true" : undefined}
                onClick={remember}
              >
                <span className="row-top">
                  <SeverityMark severity={r.severity} />
                  <time dateTime={r.detected_at} title={formatTime(r.detected_at).title}>{ago(r.detected_at)}</time>
                  {m && <span className="row-mark">{m}</span>}
                </span>
                <span className="row-headline">{r.sentence ?? r.headline}</span>
                <span className="row-meta">
                  <code>{r.stage}</code>
                  {!dataset && <span>{r.dataset}</span>}
                  <span>{statusLabel(r.status, r.needs_attention)}</span>
                  {r.last_decision && (
                    <span>{`${r.last_decision.decision}${r.last_decision.by ? ` by ${r.last_decision.by}` : ""}`}</span>
                  )}
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
