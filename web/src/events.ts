import { measure } from "./format";

const WORDS: Record<string, string> = {
  anomaly_detected: "Problem found", incident_created: "Incident opened", anomaly_attached: "Problem added to an incident",
  report_generated: "Report written", gate_evaluated: "Approval rule checked", action_proposed: "Fix suggested",
  resolution_recorded: "Decision made", action_executed: "Fix carried out", action_failed: "Fix failed", action_undone: "Fix undone",
  outcome_recorded: "Incident closed", suppression_created: "Measure muted", user_added: "Account added", user_removed: "Account removed",
  resurfaced: "Came back after the snooze ended", password_reset: "Password reset", signed_in: "Signed in", sign_in_failed: "Sign-in failed", mode_changed: "Sign-in mode changed",
};
const DECISIONS: Record<string, string> = {
  approved: "Fix approved", modified: "Another fix approved", snoozed: "Snoozed", not_a_problem: "Marked not a problem",
  wrong_diagnosis: "Diagnosis marked wrong", will_fix_manually: "Marked as fixed by hand",
};

/** An audit event in plain words; one this version does not know keeps its own name. */
export const eventName = (event: string) => WORDS[event] ?? (event.charAt(0).toUpperCase() + event.slice(1)).replace(/_/g, " ");

/** What one entry says, with the part of its detail a reader needs first. */
export function eventSentence(event: string, detail: unknown): string {
  const d = (typeof detail === "object" && detail !== null ? detail : {}) as Record<string, unknown>;
  if (event === "resolution_recorded") return DECISIONS[String(d.reason)] ?? DECISIONS[String(d.decision)] ?? eventName(event);
  if ((event === "anomaly_detected" || event === "anomaly_attached") && typeof d.metric === "string") {
    return `${eventName(event)}: ${measure(d.metric)}${typeof d.stage === "string" ? ` at ${d.stage}` : ""}`;
  }
  return eventName(event);
}

/** Who, as the page names them. */
export const personName = (by: string) => ({ system: "Sentinel", human: "A person" })[by] ?? by;
