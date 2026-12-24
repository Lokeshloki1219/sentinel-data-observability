import { Fragment, useEffect, useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { api, ApiError } from "../api";
import { eventName, eventSentence, personName } from "../events";
import type { ShellContext } from "../shell/Shell";
import { useTitle } from "../shell/Shell";
import { clock, formatTime } from "../time";
import { Cell, Mark } from "./marks";
import { useRead } from "./useRead";

type Row = { at: string; incident_id: string | null; short_id: string; event: string; actor: string; by: string; detail: unknown };
type Reply = { rows: Row[]; fetched: number; events: string[] };
type Verify = { intact: boolean; broken_at: number | null; latest_hash: string | null; unchained: number };
const LIMIT = 300;
const dayOf = (iso: string) => new Date(iso).toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });

export function Audit() {
  const { changes } = useOutletContext<ShellContext>();
  const [event, setEvent] = useState("");
  const [actor, setActor] = useState("");
  const [actors, setActors] = useState<string[]>([]); // every actor seen so far, so a filter never hides its own choices
  const [events, setEvents] = useState<string[]>([]);
  const [verified, setVerified] = useState<{ v: Verify; at: Date } | null>(null);
  const [working, setWorking] = useState(false);
  const [problem, setProblem] = useState("");
  useTitle("Audit");

  const query = `/api/audit?${new URLSearchParams({ event, actor, limit: String(LIMIT) })}`;
  const log = useRead<Reply>(query, changes);
  useEffect(() => {
    if (!log.data) return;
    setActors((a) => [...new Set([...a, ...log.data!.rows.map((r) => r.actor)])].sort());
    setEvents((e) => [...new Set([...e, ...log.data!.events])].sort());
  }, [log.data]);

  async function check(): Promise<Verify | null> {
    setWorking(true); setProblem("");
    try {
      const v = await api<Verify>("/api/audit/verify");
      setVerified({ v, at: new Date() });
      return v;
    } catch (e) {
      setProblem((e as ApiError).error);
      return null;
    } finally {
      setWorking(false);
    }
  }
  useEffect(() => { void check(); }, [changes]); // eslint-disable-line react-hooks/exhaustive-deps -- check reads nothing that changes

  async function download() {
    const v = await check();
    if (!v) return;
    if (!v.latest_hash) { setProblem("There are no audit entries yet, so there is no hash to save."); return; }
    const text = `latest_hash: ${v.latest_hash}\nchain_intact: ${v.intact ? "yes" : "no"}\nsaved: ${new Date().toISOString()}\n`;
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "sentinel-audit-latest-hash.txt";
    a.click();
    URL.revokeObjectURL(url);
  }

  const rows = log.data?.rows;
  const filtered = !!(event || actor);
  const v = verified?.v;
  return (
    <div className="page" data-state={log.problem ? "error" : rows ? "ready" : "loading"}>
      <h1>Audit</h1>
      <p role="status" className="verify">
        {v && v.latest_hash && (v.intact
          ? <Mark kind="ok">Chain intact</Mark>
          : <Mark kind="bad">{`Chain broken at entry ${v.broken_at}. Entries from there on cannot be trusted.`}</Mark>)}{" "}
        {v?.latest_hash && <span className="hint">{`Checked at ${clock(verified!.at)}.`}{v.unchained ? ` ${v.unchained} older entries were written before chaining began.` : ""}</span>}
      </p>
      <p className="hint">A changed or deleted entry breaks the chain. The newest entries are the exception: this check can't tell if they were removed or rewritten, so keep the latest hash somewhere else.</p>
      <div className="page-head audit-tools">
        <div className="form-row">
          <div className="field">
            <label htmlFor="audit-event">What happened</label>
            <select id="audit-event" className="input" value={event} onChange={(e) => setEvent(e.target.value)}>
              <option value="">Everything</option>
              {events.map((e) => <option key={e} value={e}>{eventName(e)}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="audit-actor">By</label>
            <select id="audit-actor" className="input" value={actor} onChange={(e) => setActor(e.target.value)}>
              <option value="">Everyone</option>
              {actors.map((a) => <option key={a} value={a}>{personName(a)}</option>)}
            </select>
          </div>
        </div>
        <div className="page-actions">
          <button type="button" className="button" disabled={working} onClick={() => void check()}>Check again</button>
          <button type="button" className="button" disabled={working} onClick={() => void download()}>Download latest hash</button>
        </div>
      </div>
      {(problem || log.problem) && <p className="problem" role="alert">{problem || log.problem}</p>}
      {!rows && !log.problem && <p className="hint">Loading the audit log…</p>}
      {rows && rows.length === 0 && (filtered
        ? <p>No entries match. <button type="button" className="text-button" onClick={() => { setEvent(""); setActor(""); }}>Show everything</button></p>
        : <p>No entries yet. Everything Sentinel finds and everyone's decisions are recorded here.</p>)}
      {rows && rows.length > 0 && (
        <>
          {log.data!.fetched >= LIMIT && <p className="hint">{`Showing the newest ${LIMIT} entries.`}</p>}
          <table className="stacked" aria-label="Audit entries">
            <thead><tr><th scope="col">Time</th><th scope="col">What happened</th><th scope="col">By</th><th scope="col">Incident</th><th scope="col">Detail</th></tr></thead>
            <tbody>
              {rows.map((r, i) => {
                const t = formatTime(r.at), said = eventSentence(r.event, r.detail);
                return (
                  <Fragment key={`${r.at}-${i}`}>
                    {(i === 0 || dayOf(rows[i - 1].at) !== dayOf(r.at)) && <tr className="day"><th colSpan={5} scope="rowgroup">{dayOf(r.at)}</th></tr>}
                    <tr>
                      <Cell label="Time"><time dateTime={r.at} title={t.title}>{clock(new Date(r.at))}</time></Cell>
                      <th scope="row">{said}</th>
                      <Cell label="By">{personName(r.by)}</Cell>
                      <Cell label="Incident" className={r.incident_id ? undefined : "blank"}>{r.incident_id && <Link to={`/incidents/${encodeURIComponent(r.incident_id)}`}><code>{r.short_id}</code></Link>}</Cell>
                      <td><Detail label={`detail for ${said} at ${t.text}`} detail={r.detail} /></td>
                    </tr>
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}

/** One entry's recorded detail behind a Show/Hide toggle. */
function Detail({ label, detail }: { label: string; detail: unknown }) {
  const [open, setOpen] = useState(false);
  const word = open ? "Hide" : "Show";
  return (
    <details open={open}>
      <summary aria-label={`${word} ${label}`} onClick={(e) => { e.preventDefault(); setOpen(!open); }}>{word}</summary>
      <pre className="audit-detail">{JSON.stringify(detail, null, 2)}</pre>
    </details>
  );
}
