import { useEffect, useReducer, useRef, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { api, ApiError } from "../api";
import { useIncidentHold } from "../pages/Incident";
import type { ShellContext } from "../shell/Shell";
import { formatTime } from "../time";
import { type Choice, type Option, reduce, start } from "./machine";

export type { Option };
export type Terms = { clean_runs: number; snooze_hours: number; mute_days: number; mute_margin: number };
export type Decidable = {
  rows_lost: boolean; // Sentinel was asked to keep this step's rows and couldn't
  incident_id: string; dataset: string; stage: string; status: string; decidable: boolean; can_undo: boolean;
  decisions: number; executed_action: { type: string; target: string } | null;
  options: Option[]; targets: string[]; terms: Terms; timeline: unknown[]; probe?: boolean; snoozed_until: string | null;
  anomalies: { metric: string; check_type?: string }[];
};

const VERB: Record<string, [string, string]> = {
  rerun_job: ["Rerun", "Reran"], quarantine_batch: ["Quarantine", "Quarantined"], backfill: ["Backfill", "Backfilled"],
};
const keyOf = (o: Option) => `${o.action}|${o.target}`;
function what(o: Pick<Option, "action" | "target" | "preview">, tense: 0 | 1) {
  const verb = VERB[o.action]?.[tense] ?? o.action.replace(/_/g, " ");
  const n = o.preview?.rows_affected;
  if (n === null || n === undefined) return `${verb} ${o.target}`;
  const later = o.preview?.later_stages ?? [];  // the count includes the stages after the target
  const also = later.length === 0 ? "" : later.length === 1 ? ` and ${later[0]}` : ` and ${later.length} later stages`;
  return `${verb} ${n.toLocaleString("en-US")} ${n === 1 ? "row" : "rows"} in ${o.target}${also}`;
}
const CHOICES: [Choice, string][] = [
  ["not_a_problem", "Not a problem"], ["wrong_diagnosis", "Wrong diagnosis"], ["will_fix_manually", "Fix by hand"], ["snooze", "Snooze"],
];

/** The decision strip under the chart: preview a fix, confirm it, see the result. The server re-checks everything. */
export function DecisionPanel({ incident, onChanged }: { incident: Decidable; onChanged: () => void }) {
  const [m, dispatch] = useReducer(reduce, start);
  const [changed, setChanged] = useState(false);
  const { hold, release, heldStatus } = useIncidentHold();
  const { me, changes, askName } = useOutletContext<ShellContext>();
  const result = useRef<HTMLParagraphElement>(null);
  const inflight = useRef(false); // a second click in the same tick, before the button re-renders disabled
  const seen = useRef(changes);
  const mounted = useRef(true);
  const { terms } = incident;
  const closes = `Sentinel closes the incident after ${terms.clean_runs} clean runs.`;
  // a decision goes out with what the page showed when it was started: the status, and how many decisions
  // there were, since the status alone reads the same again once someone approved and undid
  const decisions = useRef(0);
  const madeOn = () => { decisions.current = incident.decisions; return incident.status; };

  // the incident's own stage comes with the page; another stage's fixes are asked for when it is chosen
  const [stage, setStage] = useState(incident.stage);
  const [other, setOther] = useState<Option[] | null>(null);
  const [stageProblem, setStageProblem] = useState("");
  useEffect(() => { setOther(null); setStageProblem(""); }, [stage]); // a refresh keeps the last answer on screen
  useEffect(() => {
    if (stage === incident.stage) return;
    let live = true;
    api<Option[]>(`/api/incidents/${encodeURIComponent(incident.incident_id)}/options?${new URLSearchParams({ target: stage })}`)
      .then((o) => { if (live) { setOther(o); setStageProblem(""); } }, (e: ApiError) => live && setStageProblem(e.error));
    return () => { live = false; };
  }, [stage, incident]);
  const options = stage === incident.stage ? incident.options : other ?? [];
  const loading = stage !== incident.stage && other === null && !stageProblem;

  const usable = options.filter((o) => !o.refused), refused = options.filter((o) => o.refused);
  const elsewhere = incident.targets.some((t) => t !== incident.stage);
  const [suggestedRefused] = useState(incident.options.some((o) => o.suggested && o.refused)); // then the reason must show
  const option = m.fix; // the snapshot taken when it was chosen: never re-read from a later poll
  const shown = option ?? usable.find((o) => o.suggested) ?? usable[0] ?? null;
  const muted = incident.probe ? [] : [...new Set(incident.anomalies.filter((a) => a.check_type !== "schema").map((a) => a.metric))];
  const backAt = () => formatTime(new Date(Date.now() + terms.snooze_hours * 3_600_000).toISOString());

  // held from the first choice until done or back to idle, failures included, so no poll redraws a retry
  const open = m.phase !== "idle" && m.phase !== "done";
  useEffect(() => { if (open) hold(); else release(); }, [open, hold, release]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; release(); }; }, [release]);
  useEffect(() => {
    if (m.needName) document.getElementById("your-name")?.focus(); // the one name box is at the top of the page
    else if (m.phase === "done" || m.phase === "failed") result.current?.focus();
  }, [m.phase, m.message, m.error, m.needName]);
  useEffect(() => { if (me?.name) dispatch({ type: "named" }); }, [me?.name]);

  // a poll while a decision is open: look, but never redraw under the person deciding
  useEffect(() => {
    if (changes === seen.current) return;
    seen.current = changes;
    if (!open || !m.expected) return;
    api<{ status: string; timeline: unknown[] }>(`/api/incidents/${encodeURIComponent(incident.incident_id)}`).then((d) => {
      if (mounted.current && (d.status !== m.expected || d.timeline.length !== incident.timeline.length)) setChanged(true);
    }, () => {}); // only a hint: the server refuses a stale decision anyway
  }, [changes, open, incident, m.expected]);
  const drifted = open && !!m.expected && (incident.status !== m.expected || (heldStatus !== null && heldStatus !== m.expected));

  function reload() {
    setChanged(false);
    dispatch({ type: "reset" });
    onChanged(); // while still held this is remembered, and release() fetches it once
  }

  async function submit() {
    if (inflight.current) return;
    const next = reduce(m, { type: "submit" });
    if (next.phase !== "executing") return;
    inflight.current = true;
    dispatch({ type: "submit" });
    await post(next.running!, `/api/incidents/${encodeURIComponent(incident.incident_id)}`);
  }
  async function undo() {
    if (inflight.current) return;
    inflight.current = true;
    const status = madeOn();
    dispatch({ type: "undo", expected: status });
    await post("undo", `/api/incidents/${encodeURIComponent(incident.incident_id)}`, status);
  }

  async function post(running: NonNullable<typeof m.running>, base: string, expected_status = m.expected) {
    const based_on = { expected_status, expected_decisions: decisions.current };
    const [path, body]: [string, object] =
      running === "approve" ? ["approve", { action: option!.action, target: option!.target, typed: m.typed, modified: !option!.suggested, ...based_on }]
      : running === "undo" || running === "snooze" ? [running, based_on]
      : ["reject", running === "will_fix_manually" ? { reason: running, note: m.note, ...based_on } : { reason: running, ...based_on }];
    let r: { status: string; result?: { success?: boolean } };
    try {
      r = await api<typeof r>(`${base}/${path}`, { method: "POST", body });
    } catch (e) {
      inflight.current = false;
      if (mounted.current) failed(e);
      return;
    }
    inflight.current = false;
    if (!mounted.current) return; // the person moved to another incident: this answer belongs to none on screen
    if (r.result && r.result.success !== true) {
      onChanged();
      dispatch({ type: "failed", final: true, error: running === "undo"
        ? "The undo did not finish. Reload the incident to see where it stands."
        : "Your approval was saved, but the fix did not finish. Reload the incident to see where it stands." });
      return;
    }
    const message =
      running === "approve" ? `${what(option!, 1)}. ${r.status === "resolved" ? "The incident is closed." : r.status === "acted" ? closes : ""}`.trim()
      : running === "undo" ? "Undone. The incident is waiting for a decision again."
      : running === "snooze" ? "Snoozed."
      : running === "not_a_problem" ? (muted.length ? `Marked not a problem. Muted for ${terms.mute_days} days.` : "Marked not a problem.")
      : running === "wrong_diagnosis" ? "Marked the diagnosis wrong. The incident stays open for another decision."
      : `Marked as fixed by hand. ${closes}`;
    release(); // decided: let the page fetch itself now, before the list it also asks for
    onChanged();
    dispatch({ type: "succeeded", message });
  }

  function failed(e: unknown) {
    const err = e instanceof ApiError ? e : null;
    if (err?.stale) dispatch({ type: "failed", final: true, error: "This incident changed. Reload." });
    else if (err?.partial) dispatch({ type: "failed", final: true, error: err.error });
    else if (err?.busy) dispatch({ type: "failed", final: false, error: `${err.error.charAt(0).toUpperCase()}${err.error.slice(1)}.` });
    else if (err?.needName) {
      askName();
      dispatch({ type: "failed", final: false, error: err.error, needName: true });
    }
    else if (err && err.status >= 400 && err.status < 500) dispatch({ type: "failed", final: false, error: err.error });
    // no answer, or a server fault: whether it was applied is unknown, so reload rather than press again
    else dispatch({ type: "failed", final: true, error: `${err ? err.error : "Sentinel sent an unexpected reply."} Reload the incident to see where it stands.` });
  }

  const executing = m.phase === "executing";
  const locked = executing || (m.phase === "failed" && m.final); // only Reload is left after a final failure
  const controls = incident.decidable || (m.phase !== "idle" && m.phase !== "done");
  const canUndo = incident.status === "acted" && incident.can_undo;
  const ran = m.phase === "idle" && incident.status === "acted" ? incident.executed_action : null; // e.g. the page was reloaded
  const p = option?.preview;
  const doneText = m.did === "snooze" && incident.status === "snoozed" && incident.snoozed_until
    ? `Snoozed until ${formatTime(incident.snoozed_until).text}.` : m.message; // the server's time, once refetched
  const typedHint = option && !option.contract_readable ? "This dataset has no readable contract, so the fix needs typed confirmation." : "";

  return (
    <section className="decision" aria-labelledby="decide-title" data-state={m.phase}>
      <h2 id="decide-title">Decision</h2>
      {(changed || drifted) && !(m.phase === "failed" && m.final) && (
        <div className="decide-note" role="alert">
          <p>This incident changed. Reload.</p>
          <button type="button" className="button" onClick={reload}>Reload</button>
        </div>
      )}
      {(m.phase === "done" || m.phase === "failed") && (
        <div className="decide-result">
          <p ref={result} tabIndex={-1} className={m.phase === "failed" ? "problem" : undefined}>{m.phase === "done" ? doneText : m.error}</p>
          {canUndo && <button type="button" className="button" onClick={undo} disabled={executing}>Undo</button>}
          {m.phase === "failed" && m.final && <button type="button" className="button" onClick={reload}>Reload</button>}
        </div>
      )}
      {ran && (
        <div className="decide-result">
          <p>{`${what({ action: ran.type, target: ran.target }, 1)}. ${closes}`}</p>
          {canUndo && <button type="button" className="button" onClick={undo}>Undo</button>}
        </div>
      )}
      {executing && (
        <p className="hint" role="status">
          {m.running === "undo" ? "Undoing…" : m.running === "approve" ? "Applying the fix…" : "Recording your decision…"}
        </p>
      )}
      {incident.rows_lost && controls && stage === incident.stage && (
        <p className="hint">Sentinel could not keep this step's rows, for example because a column was added. It can't set them aside, so fix them where the data is stored.</p>
      )}
      {controls && (
        <>
          {loading && <p role="status" className="hint">Looking up the fixes for this step…</p>}
          {stageProblem && <p className="problem" role="alert">{stageProblem}</p>}
          {usable.length === 0 && !loading && !stageProblem && <p>{stage === incident.stage ? "No fix can be approved here. You can still reject or snooze." : `No fix can be approved on ${stage}.`}</p>}
          {usable.length > 1 && (
            <div className="decide-fix">
              <div className="field">
                <label htmlFor="decide-fix">Fix</label>
                <select id="decide-fix" className="input" value={shown ? keyOf(shown) : ""} disabled={locked}
                  onChange={(e) => {
                    const o = usable.find((x) => keyOf(x) === e.target.value);
                    if (o) dispatch({ type: "choose", fix: o, expected: madeOn() });
                  }}>
                  {usable.map((o) => <option key={keyOf(o)} value={keyOf(o)}>{what(o, 0)}{o.suggested ? " (suggested)" : ""}</option>)}
                </select>
              </div>
              {!option && shown && (
                <button type="button" className="button button-primary" disabled={locked}
                  onClick={() => dispatch({ type: "choose", fix: shown, expected: madeOn() })}>
                  Preview fix
                </button>
              )}
            </div>
          )}
          <div className="decide-other" role="group" aria-label={usable.length === 1 ? "Choices" : "Other choices"}>
            {usable.length === 1 && !option && (
              <button type="button" className={m.pending ? "button" : "button button-primary"} disabled={locked}
                onClick={() => dispatch({ type: "choose", fix: usable[0], expected: madeOn() })}>
                {`Preview: ${what(usable[0], 0)}`}
              </button>
            )}
            {CHOICES.map(([c, label]) => (
              <button key={c} type="button" className="button" aria-pressed={m.pending === c} disabled={locked}
                onClick={() => dispatch({ type: "pick", choice: c, expected: madeOn() })}>{label}</button>
            ))}
          </div>
          {option && p && (
            <div className="decide-preview">
              <p>{p.description} {p.estimated_effect}</p>
              {p.rows_affected !== null && <p className="hint">{`Rows affected: ${p.rows_affected.toLocaleString("en-US")}`}</p>}
              {m.phrase !== null && (
                <div className="field">
                  <label htmlFor="decide-typed">{`Type ${m.phrase} to confirm`}</label>
                  {typedHint && <p id="decide-typed-hint" className="hint">{typedHint}</p>}
                  <input id="decide-typed" className="input" value={m.typed} autoComplete="off" autoCapitalize="none"
                    spellCheck={false} aria-describedby={typedHint ? "decide-typed-hint" : undefined} disabled={locked}
                    onChange={(e) => dispatch({ type: "type", text: e.target.value })} />
                </div>
              )}
              <div className="decide-go">
                <button type="button" className="button button-primary" onClick={submit}
                  disabled={locked || (m.phrase !== null && m.typed !== m.phrase)}>
                  {what(option, 0)}
                </button>
                {!p.reversible && <span className="decide-warn">Can't be undone</span>}
                <button type="button" className="button" onClick={() => dispatch({ type: "cancel" })} disabled={locked}>Cancel</button>
              </div>
            </div>
          )}
          {m.pending && (
            <div className="decide-preview">
              {m.pending === "not_a_problem" && <p>{incident.probe ? "This is a test run, so nothing is muted. The incident closes." : muted.length
                ? `Sentinel mutes ${muted.join(", ")} on ${incident.stage} in ${incident.dataset} for ${terms.mute_days} days. A change more than ${terms.mute_margin} times this size still raises an incident.`
                : "Nothing is muted, because schema changes are never muted. The incident closes."}</p>}
              {m.pending === "wrong_diagnosis" && <p>The incident stays open for another decision. Sentinel remembers that this diagnosis was wrong.</p>}
              {m.pending === "will_fix_manually" && (
                <>
                  <p>{`You fix it outside Sentinel. Sentinel closes the incident after ${terms.clean_runs} clean runs.`}</p>
                  <div className="field">
                    <label htmlFor="decide-note">What you will do (optional)</label>
                    <textarea id="decide-note" className="input" rows={3} maxLength={2000} value={m.note} disabled={locked}
                      onChange={(e) => dispatch({ type: "note", text: e.target.value })} />
                  </div>
                </>
              )}
              {m.pending === "snooze" && <p>{`It comes back at ${backAt().text} if nobody decides by then.`}</p>}
              <div className="decide-go">
                <button type="button" className="button button-primary" onClick={submit} disabled={locked}>
                  {{ not_a_problem: "Mark not a problem", wrong_diagnosis: "Mark diagnosis wrong",
                    will_fix_manually: "Record fix by hand", snooze: `Snooze for ${terms.snooze_hours} hours` }[m.pending]}
                </button>
                <button type="button" className="button" onClick={() => dispatch({ type: "cancel" })} disabled={locked}>Cancel</button>
              </div>
            </div>
          )}
          {(refused.length > 0 || elsewhere) && (
            <details className="decide-more" open={suggestedRefused}>
              <summary>{!elsewhere ? "Why some fixes aren't offered" : refused.length ? "Fix another step, or see what isn't offered" : "Fix another step"}</summary>
              {elsewhere && (
                <div className="field">
                  <label htmlFor="decide-step">Fix another step of this run</label>
                  <select id="decide-step" className="input" value={stage} disabled={locked}
                    onChange={(e) => { dispatch({ type: "reset" }); setStage(e.target.value); }}>
                    {[...new Set([incident.stage, ...incident.targets])].map((t) => <option key={t} value={t}>{t === incident.stage ? `${t} (where it broke)` : t}</option>)}
                  </select>
                </div>
              )}
              {refused.map((o) => (
                <p key={keyOf(o)} className="hint">{`Not offered: ${what(o, 0)}. `}{o.refused!.split("`").map((t, i) => (i % 2 ? <code key={i}>{t}</code> : t))}</p>
              ))}
            </details>
          )}
        </>
      )}
    </section>
  );
}
