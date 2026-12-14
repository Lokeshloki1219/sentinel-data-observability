// The front page's clickable incident card: one sample incident and the three decisions a person can
// make on it. A demo: a choice only says what it would do in Sentinel (checked against
// docs/concepts/actions-and-approval.md and sentinel/governance), nothing is sent anywhere.
import { useState, type ReactNode } from "react";
import "./IncidentCard.css";

export interface SampleIncident {
  id: string;
  headline: string;
  stage: string;
  severity: string;
  diagnosis: string;
  confidence: number;
  action: { label: string; rows: number; reversible: boolean };
}

// DESIGN.md, Severity: each level has its own silhouette, so the grade never rests on colour.
const SHAPES: Record<string, string> = {
  critical: "M5.2 1.5h5.6l3.7 3.7v5.6l-3.7 3.7H5.2L1.5 10.8V5.2z",
  high: "M8 1.8l6.5 12H1.5z",
  medium: "M8 1.5l6.5 6.5-6.5 6.5L1.5 8z",
  low: "M8 2a6 6 0 1 0 0 12A6 6 0 1 0 8 2z",
};

export default function IncidentCard({ incident }: { incident: SampleIncident }) {
  const [choice, setChoice] = useState<string>();
  const { id, action } = incident;
  const rows = action.rows.toLocaleString("en-US");
  const level = incident.severity[0].toUpperCase() + incident.severity.slice(1);
  const says: Record<string, ReactNode> = {
    Approve: (
      <>
        In Sentinel you would type <code>{id}</code> to confirm. Then <code>{action.label}</code> moves the {rows} rows aside,
        and the audit log records who approved it.{action.reversible && " It can be undone."} The incident is marked resolved
        only once later runs come back clean.
      </>
    ),
    Snooze: "In Sentinel the incident leaves your list for 24 hours, then comes back to Needs attention. Your data stays as it is, and the snooze is logged.",
    "Not a problem":
      "In Sentinel the incident closes, and a 30-day rule stops a change like this one, up to half as large again, from raising an alert. This run counts towards the normal band, and the decision is logged.",
  };

  return (
    <article className="sn-card" data-incident-card aria-labelledby="sn-card-title">
      <div className="sn-card-top">
        <p className="sn-card-chip">
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path className={`sn-sev-${incident.severity}`} d={SHAPES[incident.severity]} />
          </svg>
          {level}
        </p>
        <p className="sn-card-muted">Sample data</p>
      </div>
      <h3 id="sn-card-title">{incident.headline}</h3>
      <p className="sn-card-muted">
        Stage <code>{incident.stage}</code>, incident <code>{id}</code>
      </p>
      <p>Likely cause: {incident.diagnosis}</p>
      <p className="sn-card-muted">Confidence {Math.round(incident.confidence * 100)}%</p>
      <p className="sn-card-fix">
        Proposed fix: <code>{action.label}</code> moves this run’s {rows} rows aside.
        {action.reversible ? " It can be undone." : " It cannot be undone."}
      </p>
      <div className="sn-card-choices">
        {Object.keys(says).map((name) => (
          <button type="button" key={name} className={name === "Approve" ? "primary" : undefined} onClick={() => setChoice(name)}>
            {name}
          </button>
        ))}
      </div>
      <p className="sn-card-muted">A demo: choosing only shows what Sentinel would do. Nothing is sent.</p>
      {/* Every answer sits in one cell, invisible, so the card is already as tall as the longest one. */}
      <div className="sn-card-said">
        {Object.entries(says).map(([name, text]) => (
          <p key={name} aria-hidden="true" className="sn-card-sizer">
            <strong>{name}.</strong> {text}
          </p>
        ))}
        <p aria-live="polite">
          {choice && (
            <>
              <strong>{choice}.</strong> {says[choice]}
            </>
          )}
        </p>
      </div>
    </article>
  );
}
