import { Link, Navigate } from "react-router-dom";
import { formatTime, when } from "../time";
import { Cell, ConnectFirst, StepState } from "./marks";
import { useRead } from "./useRead";

type Row = {
  dataset: string; last_run_at: string; steps: number; broke_at: string | null; severity: string | null; outside: number;
  needs_attention: number; incident_id: string | null; owner: string | null; learning: { have: number; need: number } | null;
};

/** Every dataset at once, worst first: what Data and Pipeline show until one is chosen. */
export function Overview({ page, changes }: { page: "data" | "pipeline"; changes: number }) {
  const { data, problem } = useRead<Row[]>("/api/overview", changes);
  const isData = page === "data";
  const about = (dataset: string) => `?${new URLSearchParams({ dataset })}`;
  if (data?.length === 1) return <Navigate to={{ search: about(data[0].dataset) }} replace />; // nothing to choose between
  return (
    <div className="page" data-state={problem ? "error" : data ? "ready" : "loading"}>
      <h1>{isData ? "Data" : "Pipeline"}</h1>
      <p className="hint">{isData ? "Is the data in each dataset what you expect? Choose a dataset." : "How each dataset is built, and where it broke. Choose a dataset."}</p>
      {problem && <p className="problem" role="alert">{problem}</p>}
      {!data && !problem && <p role="status" className="hint">Loading datasets…</p>}
      {data?.length === 0 && <ConnectFirst />}
      {data && data.length > 0 && (
        <table className="stacked" aria-label="Datasets">
          <thead><tr>
            <th scope="col">Dataset</th><th scope="col">State</th><th scope="col">{isData ? "Outside their range" : "Steps"}</th>
            <th scope="col">Last run</th><th scope="col">Needs attention</th><th scope="col">Owner</th>
          </tr></thead>
          <tbody>
            {data.map((d) => (
              <tr key={d.dataset}>
                <th scope="row"><Link to={{ search: about(d.dataset) }}>{d.dataset}</Link></th>
                <Cell label="State">{d.learning && !d.severity
                  ? <span className="hint">{`Learning, ${d.learning.have} of ${d.learning.need} runs`}</span> : <StepState severity={d.severity} />}</Cell>
                {isData
                  ? <Cell label="Outside">{d.outside === 0 ? "None" : d.outside === 1 ? "1 measure" : `${d.outside} measures`}</Cell>
                  : <Cell label="Steps">{d.steps}{d.broke_at && <>, broke at <code>{d.broke_at}</code></>}</Cell>}
                <Cell label="Last run"><time dateTime={d.last_run_at} title={formatTime(d.last_run_at).title}>{when(d.last_run_at)}</time></Cell>
                <Cell label="Attention">{d.incident_id
                  ? <Link to={{ pathname: `/incidents/${encodeURIComponent(d.incident_id)}`, search: about(d.dataset) }}>{d.needs_attention === 1 ? "1 incident" : `${d.needs_attention} incidents`}</Link>
                  : <span className="hint">None</span>}</Cell>
                <Cell label="Owner">{d.owner ?? <span className="hint">Not known</span>}</Cell>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
