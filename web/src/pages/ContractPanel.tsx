import { useEffect, useRef, useState } from "react";
import { api } from "../api";

type Contract = { missing: true } | ({ missing: false } & Record<string, unknown>);

const LABELS: Record<string, string> = {
  owner: "Owner",
  consumers: "Consumers",
  criticality: "Criticality",
  freshness_sla_minutes: "Freshness limit (minutes)",
  expected_volume: "Expected row count",
  accepted_null_pct: "Accepted null share",
  expected_ranges: "Expected ranges",
  unique_key: "Unique key",
  key_columns: "Key columns",
  max_duration_seconds: "Longest run (seconds)",
  max_retries: "Most retries",
  job_limits: "Job limits",
  row_rules: "Row rules",
  accepted_values: "Accepted values",
  mean_ranges: "Mean ranges",
  weekend_baseline_tz: "Weekend baseline zone",
};

function show(v: unknown): string {
  if (Array.isArray(v) && v.every((x) => typeof x !== "object" || x === null)) return v.join(", ");
  return typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
}

/** The dataset's written contract, as a disclosure in the list pane. */
export function ContractPanel({ dataset, changes }: { dataset: string; changes: number }) {
  const [contract, setContract] = useState<Contract | null>(null);
  const [problem, setProblem] = useState("");
  const shownFor = useRef(dataset);

  useEffect(() => {
    let live = true;
    if (dataset !== shownFor.current) { // another dataset's contract is never shown for this one
      shownFor.current = dataset;
      setContract(null);
      setProblem("");
    }
    api<Contract>(`/api/contract?${new URLSearchParams({ dataset })}`).then(
      (c) => live && (setContract(c), setProblem("")),
      (e: Error) => live && setProblem(e.message),
    );
    return () => {
      live = false;
    };
  }, [dataset, changes]);

  const fields = contract && !contract.missing
    ? Object.entries(LABELS).filter(([k]) => {
        const v = contract[k];
        return v !== null && v !== undefined && v !== "" && !(Array.isArray(v) && v.length === 0)
          && !(typeof v === "object" && !Array.isArray(v) && Object.keys(v).length === 0);
      })
    : [];

  return (
    <details className="contract">
      <summary>Contract for {dataset}</summary>
      {problem && <p className="form-error">{problem}</p>}
      {contract?.missing && (
        <p>
          No readable contract. Sentinel cannot check this dataset against written rules, and approving a fix
          asks you to type the incident id.
        </p>
      )}
      {contract && !contract.missing && (
        <>
          <dl className="contract-list">
            {fields.map(([k, label]) => (
              <div key={k}>
                <dt>{label}</dt>
                <dd>{show(contract[k as string])}</dd>
              </div>
            ))}
          </dl>
          <p className="hint">Anything not written here is not checked.</p>
        </>
      )}
    </details>
  );
}
