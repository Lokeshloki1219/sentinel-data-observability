// The front page's console: one sample incident at the step where Sentinel stops and asks. The rail is
// the operating loop; Sentinel has done steps 1 to 3, the visitor does 4, and their choice fills in 5,
// the pipeline and the audit log. A demo: a choice only says what it would do in Sentinel (checked
// against docs/concepts/actions-and-approval.md and sentinel/action), nothing is sent anywhere.
import { useState, type ReactNode } from "react";
import "./IncidentCard.css";
import { SHAPES } from "./severity";

export interface SampleIncident {
  id: string;
  headline: string;
  stage: string;
  downstream: string;
  severity: string;
  diagnosis: string;
  confidence: number;
  action: { label: string; rows: number; reversible: boolean };
}

type Choice = "Approve" | "Snooze" | "Not a problem";
const CHECK = "M2.5 8.5l3.5 3.5 7.5-7.5";
const Ok = () => (
  <svg viewBox="0 0 16 16" aria-hidden="true">
    <path className="sn-ok" d={CHECK} />
  </svg>
);

export default function IncidentCard({ incident }: { incident: SampleIncident }) {
  const [choice, setChoice] = useState<Choice>();
  const { id, action, stage, downstream } = incident;
  const rows = action.rows.toLocaleString("en-US");
  const level = incident.severity[0].toUpperCase() + incident.severity.slice(1);
  const Sev = () => (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path className={`sn-sev-${incident.severity}`} d={SHAPES[incident.severity]} />
    </svg>
  );

  // For each choice: what Sentinel would do, how step 5 reads, the audit line, and the two stages after it.
  const outcomes: Record<Choice, { says: ReactNode; done: string; log: ReactNode; stage?: string; after?: string }> = {
    Approve: {
      says: (
        <>
          In Sentinel you would type <code>{id}</code> to confirm. Then <code>{action.label}</code> moves this run’s rows
          aside in <code>{stage}</code> and in <code>{downstream}</code>, which is built from it.
          {action.reversible && " It can be undone."}
        </>
      ),
      done: "Rows set aside; resolves on the next clean run",
      log: (
        <>
          You approved <code>{action.label}</code>, {rows} rows
        </>
      ),
      stage: "Set aside",
      after: "Set aside",
    },
    Snooze: {
      says: "In Sentinel the incident leaves your list for 24 hours, then comes back. Your data stays as it is.",
      done: "Back on your list in 24 hours",
      log: "You snoozed the incident for 24 hours",
    },
    "Not a problem": {
      says: "In Sentinel the incident closes, and for 30 days a change like this one, up to half as large again, raises no alert.",
      done: "Closed, with a 30-day rule",
      log: "You marked it not a problem",
      stage: "Accepted",
      after: "OK",
    },
  };
  const now = choice && outcomes[choice];
  const steps = ["Your pipeline runs", "Sentinel flags the run", "Sentinel explains why", "You decide", now?.done ?? "Sentinel does what you chose"];

  return (
    <div className="sn-console" data-console data-chosen={choice ? "" : undefined}>
      <div className="sn-console-head">
        <p>One incident, start to finish</p>
        <p className="sn-muted">Sample data</p>
      </div>

      <ol className="sn-rail" aria-label="How Sentinel handles a bad run">
        {steps.map((text, i) => {
          const state = i < 3 || choice ? "done" : i === 3 ? "now" : "next";
          return (
            <li key={i} className={`sn-step-${state}`} aria-current={state === "now" ? "step" : undefined}>
              <span className="sn-step-mark" aria-hidden="true">
                {state === "done" ? <Ok /> : i + 1}
              </span>
              <span key={text} className="sn-step-text">
                {text}
              </span>
            </li>
          );
        })}
      </ol>

      <ul className="sn-pipe" aria-label="Pipeline stages">
        <li>
          <code>raw</code>
          <span className="sn-status">
            <Ok />
            OK
          </span>
        </li>
        <li className={now?.stage ? undefined : "sn-pipe-bad"}>
          <code>{stage}</code>
          <span className="sn-status" key={`s-${choice}`}>
            {now?.stage ? <Ok /> : <Sev />}
            {now?.stage ?? level}
          </span>
        </li>
        <li>
          <code>{downstream}</code>
          <span className={now?.after ? "sn-status" : "sn-status sn-muted"} key={`d-${choice}`}>
            {now?.after && <Ok />}
            {now?.after ?? "Built from it"}
          </span>
        </li>
      </ul>

      <article className="sn-card" data-incident-card aria-labelledby="sn-card-title">
        <p className="sn-card-chip">
          <Sev />
          {level}
          <span className="sn-muted">
            · <code>{stage}</code> · incident <code>{id}</code>
          </span>
        </p>
        <h3 id="sn-card-title">{incident.headline}</h3>
        <p>
          <strong>Likely cause</strong> ({Math.round(incident.confidence * 100)}% confident): {incident.diagnosis}
        </p>
        <p className="sn-card-fix">
          <strong>Proposed fix</strong>: <code>{action.label}</code> moves this run’s {rows} rows aside, here and in{" "}
          <code>{downstream}</code>.{action.reversible ? " It can be undone." : " It cannot be undone."}
        </p>
        <div className="sn-card-choices">
          {(Object.keys(outcomes) as Choice[]).map((name) => (
            <button
              type="button"
              key={name}
              className={name === "Approve" ? "primary" : undefined}
              aria-pressed={choice === name}
              onClick={() => setChoice(name)}
            >
              {name}
            </button>
          ))}
        </div>
        {/* Every answer sits in one cell, invisible, so the card is already as tall as the longest one. */}
        <div className="sn-card-said">
          {(Object.keys(outcomes) as Choice[]).map((name) => (
            <p key={name} aria-hidden="true" className="sn-card-sizer">
              <strong>{name}.</strong> {outcomes[name].says}
            </p>
          ))}
          <p aria-live="polite">
            {now ? (
              <>
                <strong>{choice}.</strong> {now.says}
              </>
            ) : (
              <span className="sn-muted">Choose one to see what Sentinel would do. Nothing is sent.</span>
            )}
          </p>
        </div>
      </article>

      <div className="sn-audit">
        <p className="sn-muted">Audit log</p>
        <ul>
          <li>
            <span className="sn-time">09:31</span> Sentinel opened incident <code>{id}</code>
          </li>
          <li className={choice ? "sn-new" : "sn-muted"} key={`a-${choice}`}>
            <span className="sn-time">{choice ? "09:42" : "next"}</span> {now ? now.log : "Waiting for your decision"}
          </li>
        </ul>
      </div>
    </div>
  );
}
