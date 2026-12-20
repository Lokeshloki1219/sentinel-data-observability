import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api";
import { useTitle } from "../shell/Shell";
import { formatTime } from "../time";
import { Mark, TableScroll } from "./marks";
import { useRead } from "./useRead";
import { useOutletContext } from "react-router-dom";
import type { ShellContext } from "../shell/Shell";

type Row = { at: string; incident_id: string | null; short_id: string; event: string; actor: string; by: string; detail: unknown };
type Reply = { rows: Row[]; fetched: number; events: string[] };
type Verify = { intact: boolean; broken_at: number | null; latest_hash: string | null; unchained: number };
const LIMIT = 300;

export function Audit() {
  const { changes } = useOutletContext<ShellContext>();
  const [event, setEvent] = useState("");
  const [actor, setActor] = useState("");
  const [actors, setActors] = useState<string[]>([]); // every actor seen so far, so a filter never hides its own choices
  const [events, setEvents] = useState<string[]>([]);
  const [verified, setVerified] = useState<Verify | null>(null);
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
      setVerified(v);
      return v;
    } catch (e) {
      setProblem((e as ApiError).error);
      return null;
    } finally {
      setWorking(false);
    }
  }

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
  return (
    <div className="page" data-state={log.problem ? "error" : rows ? "ready" : "loading"}>
      <h1>Audit</h1>
      <p className="hint">Every decision and detection is chained to the one before it, so a changed entry shows.</p>
      <div className="form-row">
        <div className="field">
          <label htmlFor="audit-event">Event</label>
          <select id="audit-event" className="input" value={event} onChange={(e) => setEvent(e.target.value)}>
            <option value="">All events</option>
            {events.map((e) => <option key={e} value={e}>{e}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="audit-actor">Actor</label>
          <select id="audit-actor" className="input" value={actor} onChange={(e) => setActor(e.target.value)}>
            <option value="">All actors</option>
            {actors.map((a) => <option key={a} value={a}>{a}</option>)}
          </select>
        </div>
        <button type="button" className="button" disabled={working} onClick={() => void check()}>Verify the chain</button>
        <button type="button" className="button" disabled={working} onClick={() => void download()}>Download latest hash</button>
      </div>
      <p role="status" className="verify">
        {verified && (verified.intact
          ? <Mark kind="ok">{`Chain intact.${verified.unchained ? ` ${verified.unchained} older entries were written before chaining began.` : ""}`}</Mark>
          : <Mark kind="bad">{`Chain broken at entry ${verified.broken_at}. Entries from there on cannot be trusted.`}</Mark>)}
        {verified?.latest_hash && <span className="hint"> Latest hash: <code>{verified.latest_hash}</code></span>}
      </p>
      {(problem || log.problem) && <p className="problem" role="alert">{problem || log.problem}</p>}
      {!rows && !log.problem && <p className="hint">Loading the audit log…</p>}
      {rows && rows.length === 0 && <p>{filtered ? "No entries match these filters." : "No audit entries yet."}</p>}
      {rows && rows.length > 0 && (
        <>
          {log.data!.fetched >= LIMIT && <p className="hint">{`Showing the newest ${LIMIT} entries.`}</p>}
          <TableScroll label="Audit entries"><table className="chart-table">
            <thead><tr><th scope="col">Time</th><th scope="col">Event</th><th scope="col">By</th><th scope="col">Incident</th><th scope="col">Detail</th></tr></thead>
            <tbody>
              {rows.map((r, i) => {
                const t = formatTime(r.at);
                return (
                  <tr key={`${r.at}-${i}`}>
                    <td><time dateTime={r.at} title={t.title}>{t.text}</time></td>
                    <td>{r.event}</td>
                    <td>{r.by}</td>
                    <td>{r.incident_id ? <Link to={`/incidents/${encodeURIComponent(r.incident_id)}`}>{r.short_id}</Link> : ""}</td>
                    <td><Detail label={`detail for ${r.event} at ${t.text}`} detail={r.detail} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table></TableScroll>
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
