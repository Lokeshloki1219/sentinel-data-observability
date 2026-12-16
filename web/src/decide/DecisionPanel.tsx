import { useEffect, useReducer, useRef, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { api, ApiError } from "../api";
import { useIncidentHold } from "../pages/Incident";
import type { ShellContext } from "../shell/Shell";
import { NamePrompt } from "../shell/NamePrompt";
import { formatTime } from "../time";
import { type Choice, reduce, start } from "./machine";

export type Option = {
  action: string; target: string; suggested: boolean; refused?: string;
  gate?: string; needs_phrase?: boolean; phrase?: string | null; contract_readable?: boolean;
  preview?: { description: string; estimated_effect: string; reversible: boolean; risk_tier: string; rows_affected: number | null };
};
export type Terms = { clean_runs: number; snooze_hours: number; mute_days: number; mute_margin: number };
export type Decidable = {
  incident_id: string; dataset: string; stage: string; status: string; decidable: boolean; can_undo: boolean;
  options: Option[]; terms: Terms; timeline: unknown[];
  anomalies: { metric: string; check_type?: string }[];
};

const VERB: Record<string, [string, string]> = {
  rerun_job: ["Rerun", "Reran"], quarantine_batch: ["Quarantine", "Quarantined"], backfill: ["Backfill", "Backfilled"],
};
const keyOf = (o: Option) => `${o.action}|${o.target}`;
function what(o: Option, tense: 0 | 1) {
  const verb = VERB[o.action]?.[tense] ?? o.action.replace(/_/g, " ");
  const n = o.preview?.rows_affected;
  if (n === null || n === undefined) return `${verb} ${o.target}`;
  return `${verb} ${n.toLocaleString("en-US")} ${n === 1 ? "row" : "rows"} in ${o.target}`;
}
const CHOICES: [Choice, string][] = [
  ["not_a_problem", "Not a problem"], ["wrong_diagnosis", "Wrong diagnosis"], ["will_fix_manually", "Fix by hand"], ["snooze", "Snooze"],
];

/** The decision strip under the chart: preview a fix, confirm it, see the result. The server re-checks everything. */
export function DecisionPanel({ incident, onChanged }: { incident: Decidable; onChanged: () => void }) {
  const [m, dispatch] = useReducer(reduce, start);
  const [changed, setChanged] = useState(false);
  const { hold, release } = useIncidentHold();
  const { changes } = useOutletContext<ShellContext>();
  const result = useRef<HTMLParagraphElement>(null);
  const inflight = useRef(false); // a second click in the same tick, before the button re-renders disabled
  const seen = useRef(changes);
  const { terms } = incident;

  const usable = incident.options.filter((o) => !o.refused);
  const option = usable.find((o) => keyOf(o) === m.option) ?? null;
  const shown = option ?? usable.find((o) => o.suggested) ?? usable[0] ?? null;
  const muted = [...new Set(incident.anomalies.filter((a) => a.check_type !== "schema").map((a) => a.metric))];
  const backAt = () => formatTime(new Date(Date.now() + terms.snooze_hours * 3_600_000).toISOString());

  const open = m.phase !== "idle" && m.phase !== "done" && m.phase !== "failed";
  useEffect(() => { if (open) hold(); else release(); }, [open, hold, release]);
  useEffect(() => release, [release]);
  useEffect(() => { if (m.phase === "done" || m.phase === "failed") result.current?.focus(); }, [m.phase, m.message, m.error]);

  // a poll while a decision is open: look, but never redraw under the person deciding
  useEffect(() => {
    if (changes === seen.current) return;
    seen.current = changes;
    if (!open) return;
    api<{ status: string; timeline: unknown[] }>(`/api/incidents/${encodeURIComponent(incident.incident_id)}`).then((d) => {
      if (d.status !== incident.status || d.timeline.length !== incident.timeline.length) setChanged(true);
    }, () => {}); // only a hint: the server refuses a stale decision anyway
  }, [changes, open, incident]);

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
    dispatch({ type: "undo" });
    await post("undo", `/api/incidents/${encodeURIComponent(incident.incident_id)}`);
  }

  async function post(running: NonNullable<typeof m.running>, base: string) {
    const expected_status = incident.status;
    const [path, body]: [string, object] =
      running === "approve" ? ["approve", { action: option!.action, target: option!.target, typed: m.typed, modified: !option!.suggested, expected_status }]
      : running === "undo" || running === "snooze" ? [running, { expected_status }]
      : ["reject", running === "will_fix_manually" ? { reason: running, note: m.note, expected_status } : { reason: running, expected_status }];
    const snoozedTill = backAt().text;
    try {
      const r = await api<{ status: string; result?: { success?: boolean } }>(`${base}/${path}`, { method: "POST", body });
      if (r.result && r.result.success !== true) {
        onChanged();
        dispatch({ type: "failed", final: true, error: running === "undo"
          ? "The undo did not finish. Reload the incident to see where it stands."
          : "Your approval was saved, but the fix did not finish. Reload the incident to see where it stands." });
        return;
      }
      const closes = `Sentinel closes the incident after ${terms.clean_runs} clean runs.`;
      const message =
        running === "approve" ? `${what(option!, 1)}. ${r.status === "resolved" ? "The incident is closed." : r.status === "acted" ? closes : ""}`.trim()
        : running === "undo" ? "Undone. The incident is waiting for a decision again."
        : running === "snooze" ? `Snoozed until ${snoozedTill}.`
        : running === "not_a_problem" ? (muted.length ? `Marked not a problem. Muted for ${terms.mute_days} days.` : "Marked not a problem.")
        : running === "wrong_diagnosis" ? "Marked the diagnosis wrong. The incident stays open for another decision."
        : `Marked as fixed by hand. ${closes}`;
      onChanged();
      dispatch({ type: "succeeded", message });
    } catch (e) {
      const err = e instanceof ApiError ? e : null;
      if (err?.stale) dispatch({ type: "failed", final: true, error: "This incident changed. Reload." });
      else if (err?.partial) dispatch({ type: "failed", final: true, error: err.error });
      else if (err?.busy) dispatch({ type: "failed", final: false, error: `${err.error.charAt(0).toUpperCase()}${err.error.slice(1)}.` });
      else if (err?.needName) dispatch({ type: "failed", final: false, error: err.error, needName: true });
      else if (err && err.status >= 400 && err.status < 500) dispatch({ type: "failed", final: false, error: err.error });
      // no answer, or a server fault: whether it was applied is unknown, so reload rather than press again
      else dispatch({ type: "failed", final: true, error: `${err ? err.error : "Sentinel sent an unexpected reply."} Reload the incident to see where it stands.` });
    } finally {
      inflight.current = false;
    }
  }

  const executing = m.phase === "executing";
  const controls = incident.decidable || (m.phase !== "idle" && m.phase !== "done");
  const canUndo = incident.status === "acted" && incident.can_undo;
  const p = option?.preview;
  const typedHint = option && !option.contract_readable ? "This dataset has no readable contract, so the fix needs typed confirmation." : "";

  return (
    <section className="decision" aria-labelledby="decide-title" data-state={m.phase}>
      <h2 id="decide-title">Decision</h2>
      {changed && !(m.phase === "failed" && m.final) && (
        <div className="decide-note" role="alert">
          <p>This incident changed. Reload.</p>
          <button type="button" className="button" onClick={reload}>Reload</button>
        </div>
      )}
      {(m.phase === "done" || m.phase === "failed") && (
        <div className="decide-result">
          <p ref={result} tabIndex={-1} className={m.phase === "failed" ? "problem" : undefined}>{m.phase === "done" ? m.message : m.error}</p>
          {canUndo && <button type="button" className="button" onClick={undo} disabled={executing}>Undo</button>}
          {m.phase === "failed" && m.final && <button type="button" className="button" onClick={reload}>Reload</button>}
        </div>
      )}
      {m.phase === "executing" && m.running === "undo" && <p className="hint" role="status">Undoing…</p>}
      {m.needName && <NamePrompt onSaved={() => dispatch({ type: "named" })} />}
      {controls && (
        <>
          {usable.length === 0 && <p>No fix can be approved here. You can still reject or snooze.</p>}
          {usable.length > 0 && (
            <div className="decide-fix">
              <div className="field">
                <label htmlFor="decide-fix">Fix</label>
                <select id="decide-fix" className="input" value={shown ? keyOf(shown) : ""} disabled={executing}
                  onChange={(e) => {
                    const o = usable.find((x) => keyOf(x) === e.target.value)!;
                    dispatch({ type: "choose", option: keyOf(o), phrase: o.needs_phrase ? o.phrase ?? null : null });
                  }}>
                  {usable.map((o) => <option key={keyOf(o)} value={keyOf(o)}>{what(o, 0)}{o.suggested ? " (suggested)" : ""}</option>)}
                </select>
              </div>
              {!option && shown && (
                <button type="button" className="button" disabled={executing}
                  onClick={() => dispatch({ type: "choose", option: keyOf(shown), phrase: shown.needs_phrase ? shown.phrase ?? null : null })}>
                  Preview fix
                </button>
              )}
            </div>
          )}
          {incident.options.filter((o) => o.refused).map((o) => (
            <p key={keyOf(o)} className="hint">{`${what(o, 0)}: ${o.refused}`}</p>
          ))}
          {option && p && (
            <div className="decide-preview">
              <p>{p.description} {p.estimated_effect}</p>
              {p.rows_affected !== null && <p className="hint">{`Rows affected: ${p.rows_affected.toLocaleString("en-US")}`}</p>}
              {m.phrase !== null && (
                <div className="field">
                  <label htmlFor="decide-typed">{`Type ${m.phrase} to confirm`}</label>
                  {typedHint && <p id="decide-typed-hint" className="hint">{typedHint}</p>}
                  <input id="decide-typed" className="input" value={m.typed} autoComplete="off" autoCapitalize="none"
                    spellCheck={false} aria-describedby={typedHint ? "decide-typed-hint" : undefined} disabled={executing}
                    onChange={(e) => dispatch({ type: "type", text: e.target.value })} />
                </div>
              )}
              <div className="decide-go">
                <button type="button" className="button button-primary" onClick={submit}
                  disabled={executing || (m.phase === "failed" && m.final) || (m.phrase !== null && m.typed !== m.phrase)}>
                  {what(option, 0)}
                </button>
                {!p.reversible && <span className="decide-warn">Can't be undone</span>}
                <button type="button" className="button" onClick={() => dispatch({ type: "cancel" })} disabled={executing}>Cancel</button>
              </div>
            </div>
          )}
          {m.pending && (
            <div className="decide-preview">
              {m.pending === "not_a_problem" && <p>{muted.length
                ? `Sentinel mutes ${muted.join(", ")} on ${incident.stage} in ${incident.dataset} for ${terms.mute_days} days. A change more than ${terms.mute_margin} times this size still raises an incident.`
                : "Nothing is muted, because schema changes are never muted. The incident closes."}</p>}
              {m.pending === "wrong_diagnosis" && <p>The incident stays open for another decision. Sentinel remembers that this diagnosis was wrong.</p>}
              {m.pending === "will_fix_manually" && (
                <>
                  <p>{`You fix it outside Sentinel. Sentinel closes the incident after ${terms.clean_runs} clean runs.`}</p>
                  <div className="field">
                    <label htmlFor="decide-note">What you will do (optional)</label>
                    <textarea id="decide-note" className="input" rows={3} maxLength={2000} value={m.note} disabled={executing}
                      onChange={(e) => dispatch({ type: "note", text: e.target.value })} />
                  </div>
                </>
              )}
              {m.pending === "snooze" && <p>{`It comes back at ${backAt().text} if nobody decides by then.`}</p>}
              <div className="decide-go">
                <button type="button" className="button button-primary" onClick={submit} disabled={executing || (m.phase === "failed" && m.final)}>
                  {{ not_a_problem: "Mark not a problem", wrong_diagnosis: "Mark diagnosis wrong",
                    will_fix_manually: "Record fix by hand", snooze: `Snooze for ${terms.snooze_hours} hours` }[m.pending]}
                </button>
                <button type="button" className="button" onClick={() => dispatch({ type: "cancel" })} disabled={executing}>Cancel</button>
              </div>
            </div>
          )}
          <div className="decide-other" role="group" aria-label="Other choices">
            {CHOICES.map(([c, label]) => (
              <button key={c} type="button" className="button" aria-pressed={m.pending === c} disabled={executing}
                onClick={() => dispatch({ type: "pick", choice: c })}>{label}</button>
            ))}
          </div>
        </>
      )}
    </section>
  );
}
