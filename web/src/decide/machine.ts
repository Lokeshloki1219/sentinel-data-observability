/** The decision strip's states. Pure: every transition is here and unit-tested; the panel only renders.
 *
 *  idle --choose--> preview --type(exact phrase)--> ready --submit--> executing --succeeded--> done
 *  any but executing --choose--> preview (typed cleared)   --pick--> confirm --submit--> executing
 *  executing --failed--> failed (keeps the choice; submit again unless final)   done|failed --undo--> executing
 *  A one-click fix needs no phrase, so it is submitted straight from preview. */

export type DecideState = "idle" | "preview" | "ready" | "confirm" | "executing" | "done" | "failed";
export type Choice = "not_a_problem" | "wrong_diagnosis" | "will_fix_manually" | "snooze";

export type Machine = {
  phase: DecideState;
  option: string | null; // "action|target" of the previewed fix
  phrase: string | null; // what the gate asks to be typed, if anything
  typed: string;
  pending: Choice | null; // the reject or snooze being confirmed
  note: string;
  running: "approve" | Choice | "undo" | null;
  message: string; // done
  error: string; // failed
  final: boolean; // failed in a way pressing again can't fix: reload instead
  needName: boolean;
};

export type Event =
  | { type: "choose"; option: string; phrase: string | null }
  | { type: "type"; text: string }
  | { type: "pick"; choice: Choice }
  | { type: "note"; text: string }
  | { type: "cancel" }
  | { type: "reset" }
  | { type: "submit" }
  | { type: "undo" }
  | { type: "succeeded"; message: string }
  | { type: "failed"; error: string; final: boolean; needName?: boolean }
  | { type: "named" };

export const start: Machine = {
  phase: "idle", option: null, phrase: null, typed: "", pending: null, note: "", running: null,
  message: "", error: "", final: false, needName: false,
};

const approvable = (m: Machine) => m.option !== null && (m.phrase === null || m.typed === m.phrase);

export function reduce(m: Machine, e: Event): Machine {
  if (m.phase === "executing") {
    if (e.type === "succeeded") return { ...start, phase: "done", message: e.message };
    if (e.type === "failed") return { ...m, phase: "failed", running: null, error: e.error, final: e.final, needName: !!e.needName };
    return m; // nothing else while the request is out
  }
  switch (e.type) {
    case "choose":
      return { ...start, phase: "preview", option: e.option, phrase: e.phrase };
    case "type":
      if (m.option === null || !["preview", "ready", "failed"].includes(m.phase)) return m;
      return { ...m, phase: m.phrase !== null && e.text === m.phrase ? "ready" : "preview", typed: e.text, error: "", final: false, needName: false };
    case "pick":
      return { ...start, phase: "confirm", pending: e.choice };
    case "note":
      return m.pending === null ? m : { ...m, note: e.text };
    case "cancel":
    case "reset":
      return start;
    case "submit":
      if (m.phase === "failed" && m.final) return m;
      if (!["preview", "ready", "confirm", "failed"].includes(m.phase)) return m;
      if (m.pending !== null) return { ...m, phase: "executing", running: m.pending, error: "", needName: false };
      return approvable(m) ? { ...m, phase: "executing", running: "approve", error: "", needName: false } : m;
    case "undo":
      return m.phase === "done" || (m.phase === "failed" && !m.final) ? { ...start, phase: "executing", running: "undo" } : m;
    case "named":
      return m.phase === "failed" && m.needName
        ? { ...m, needName: false, error: "Name saved. Press the button again to record your decision." }
        : m;
    default:
      return m; // a late succeeded/failed after a reset
  }
}
