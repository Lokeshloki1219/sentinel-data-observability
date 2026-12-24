/** The decision strip's states. Pure: every transition is here and unit-tested; the panel only renders.
 *
 *  idle --choose--> preview --type(exact phrase)--> ready --submit--> executing --succeeded--> done
 *  any but executing or a final failure --choose--> preview (typed cleared)   --pick--> confirm --submit--> executing
 *  executing --failed--> failed (keeps the snapshot; submit again unless final)   idle|done|failed --undo--> executing
 *  failed(final) takes only reset or cancel: the outcome is partial or unknown, so the way on is Reload.
 *  A one-click fix needs no phrase, so it is submitted straight from preview.
 *  choose, pick and undo snapshot the fix and the status they were made on; only the snapshot is ever posted. */

export type Option = {
  action: string; target: string; suggested: boolean; refused?: string;
  gate?: string; needs_phrase?: boolean; phrase?: string | null; contract_readable?: boolean;
  preview?: { description: string; estimated_effect: string; reversible: boolean; risk_tier: string; rows_affected: number | null; later_stages?: string[] };
};
export type DecideState = "idle" | "preview" | "ready" | "confirm" | "executing" | "done" | "failed";
export type Choice = "not_a_problem" | "wrong_diagnosis" | "will_fix_manually" | "snooze";
type Running = "approve" | Choice | "undo";

export type Machine = {
  phase: DecideState;
  fix: Option | null; // the previewed fix, as it was when chosen
  expected: string; // the incident status the decision was made on
  phrase: string | null; // what the gate asks to be typed, if anything
  typed: string;
  pending: Choice | null; // the reject or snooze being confirmed
  note: string;
  running: Running | null;
  did: Running | null; // done: what was done
  message: string; // done
  error: string; // failed
  final: boolean; // failed in a way pressing again can't fix: reload instead
  needName: boolean;
};

export type Event =
  | { type: "choose"; fix: Option; expected: string }
  | { type: "type"; text: string }
  | { type: "pick"; choice: Choice; expected: string }
  | { type: "note"; text: string }
  | { type: "cancel" }
  | { type: "reset" }
  | { type: "submit" }
  | { type: "undo"; expected: string }
  | { type: "succeeded"; message: string }
  | { type: "failed"; error: string; final: boolean; needName?: boolean }
  | { type: "named" };

export const start: Machine = {
  phase: "idle", fix: null, expected: "", phrase: null, typed: "", pending: null, note: "", running: null, did: null,
  message: "", error: "", final: false, needName: false,
};

const approvable = (m: Machine) => m.fix !== null && (m.phrase === null || m.typed === m.phrase);

export function reduce(m: Machine, e: Event): Machine {
  if (m.phase === "executing") {
    if (e.type === "succeeded") return { ...start, phase: "done", message: e.message, did: m.running };
    if (e.type === "failed") return { ...m, phase: "failed", running: null, error: e.error, final: e.final, needName: !!e.needName };
    return m; // nothing else while the request is out
  }
  if (m.phase === "failed" && m.final && e.type !== "reset" && e.type !== "cancel") return m;
  switch (e.type) {
    case "choose":
      return { ...start, phase: "preview", fix: e.fix, expected: e.expected, phrase: e.fix.needs_phrase ? e.fix.phrase ?? null : null };
    case "type":
      if (m.fix === null || !["preview", "ready", "failed"].includes(m.phase)) return m;
      return { ...m, phase: m.phrase !== null && e.text === m.phrase ? "ready" : "preview", typed: e.text, error: "", needName: false };
    case "pick":
      return { ...start, phase: "confirm", pending: e.choice, expected: e.expected };
    case "note":
      return m.pending === null ? m : { ...m, note: e.text };
    case "cancel":
    case "reset":
      return start;
    case "submit":
      if (!["preview", "ready", "confirm", "failed"].includes(m.phase)) return m;
      if (m.pending !== null) return { ...m, phase: "executing", running: m.pending, error: "", needName: false };
      return approvable(m) ? { ...m, phase: "executing", running: "approve", error: "", needName: false } : m;
    case "undo":
      return ["idle", "done", "failed"].includes(m.phase) ? { ...start, phase: "executing", running: "undo", expected: e.expected } : m;
    case "named":
      return m.phase === "failed" && m.needName
        ? { ...m, needName: false, error: "Name saved. Press the button again to record your decision." }
        : m;
    default:
      return m; // a late succeeded/failed after a reset
  }
}
