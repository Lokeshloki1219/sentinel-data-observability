import { useEffect } from "react";
import { Link, useNavigate, useOutletContext, useSearchParams } from "react-router-dom";
import type { ShellContext } from "../shell/Shell";
import { ConnectFirst } from "./marks";
import { useRead } from "./useRead";

/** Beside the list while no incident is chosen: what to do next, which depends on what there is. */
export function NothingChosen() {
  const { changes } = useOutletContext<ShellContext>();
  const [params] = useSearchParams();
  const dataset = params.get("dataset") ?? "";
  const about = dataset ? `?${new URLSearchParams({ dataset })}` : "";
  const { data } = useRead<{ rows: { id: string }[]; header: { needs_attention: number; runs: number } }>(`/api/incidents?${new URLSearchParams({ view: "attention", ...(dataset ? { dataset } : {}) })}`, changes);
  // On a wide screen the pane would be empty, so open the most serious one. Not while the reader filters, or has a
  // control in hand: opening an incident moves the focus to its headline.
  const navigate = useNavigate();
  const first = data?.rows[0]?.id;
  const plain = ["view", "q", "severity"].every((k) => !params.get(k));
  useEffect(() => {
    if (first && plain && window.matchMedia?.("(min-width: 64rem)").matches && !document.activeElement?.matches("input, select, button")) {
      navigate({ pathname: `/incidents/${encodeURIComponent(first)}`, search: about }, { replace: true });
    }
  }, [first, plain, about, navigate]);
  if (data?.header.runs === 0 && !dataset) return <div className="page"><h2>Connect your first pipeline</h2><ConnectFirst /></div>;
  if (data?.header.needs_attention === 0) {
    return (
      <div className="page">
        <h2>Nothing needs attention</h2>
        <p>Sentinel opens an incident here when a run falls outside its contract or its usual range.</p>
        <p className="inc-go">
          <Link className="button" to={{ pathname: "/health", search: about }}>Check the data</Link>
          <Link className="button" to={{ pathname: "/flow", search: about }}>See the pipelines</Link>
        </p>
      </div>
    );
  }
  return <div className="page"><h2>No incident selected</h2><p>Choose an incident from the list.</p></div>;
}
