import { duration } from "../format";
import { SEVERITY } from "./Incidents";
import { useRead } from "./useRead";

type Range = { min: number; max: number };
type Contract = { missing: true } | {
  missing: false; owner?: string; consumers?: string[]; criticality?: string; freshness_sla_minutes?: number;
  expected_schedule_cron?: string; schedule_tz?: string | null;
  expected_volume?: { min_rows: number; max_rows: number } | null; accepted_null_pct?: Record<string, number>;
  expected_ranges?: Record<string, Range>; mean_ranges?: Record<string, Range>; unique_key?: string[]; key_columns?: string[];
  max_duration_seconds?: number | null; max_retries?: number | null;
  job_limits?: Record<string, { max_duration_seconds: number | null; max_retries: number | null }>;
  row_rules?: { name: string; expr: string; where?: string | null; max_violation_pct?: number }[];
  accepted_values?: Record<string, unknown[]>; weekend_baseline_tz?: string | null;
};

const n = (v: number) => v.toLocaleString();
const pct = (v: number) => `${(v * 100).toLocaleString(undefined, { maximumFractionDigits: 2 })}%`;
const lines = <T,>(map: Record<string, T> | undefined, say: (key: string, value: T) => string) => Object.entries(map ?? {}).map(([k, v]) => say(k, v));

/** The contract in words: a label and one or more lines for each thing it sets. */
function terms(c: Extract<Contract, { missing: false }>): [string, string[]][] {
  const limits = (l: { max_duration_seconds: number | null; max_retries: number | null }) =>
    [l.max_duration_seconds !== null && `up to ${duration(l.max_duration_seconds)}`, l.max_retries !== null && `${l.max_retries} retries`].filter(Boolean).join(", ");
  const all: [string, (string | false | null | undefined)[]][] = [
    ["Importance", [c.criticality && (SEVERITY[c.criticality] ?? c.criticality)]],
    ["Owner", [c.owner]],
    ["Used by", [c.consumers?.join(", ")]],
    ["Runs due", [c.expected_schedule_cron && `${c.expected_schedule_cron}, ${c.schedule_tz ?? "UTC"}`]],
    ["New data within", [!!c.freshness_sla_minutes && duration(c.freshness_sla_minutes * 60)]],
    ["Rows per run", [c.expected_volume && `${n(c.expected_volume.min_rows)} to ${n(c.expected_volume.max_rows)}`]],
    ["Unique", [c.unique_key?.join(", ")]],
    ["Key columns", [c.key_columns?.join(", ")]],
    ["Empty values allowed", lines(c.accepted_null_pct, (k, v) => (v ? `${k} up to ${pct(v)}` : `${k} none`))],
    ["Values between", lines(c.expected_ranges, (k, r) => `${k} ${n(r.min)} to ${n(r.max)}`)],
    ["Average between", lines(c.mean_ranges, (k, r) => `${k} ${n(r.min)} to ${n(r.max)}`)],
    ["Allowed values", lines(c.accepted_values, (k, v) => `${k}: ${v.join(", ")}`)],
    ["Rules", (c.row_rules ?? []).map((r) => `${r.name}: ${r.expr}${r.where ? `, where ${r.where}` : ""}${r.max_violation_pct ? `, up to ${pct(r.max_violation_pct)} may break it` : ""}`)],
    ["Longest run", [typeof c.max_duration_seconds === "number" && duration(c.max_duration_seconds)]],
    ["Retries", [typeof c.max_retries === "number" && `up to ${c.max_retries}`]],
    ["Job limits", lines(c.job_limits, (k, l) => `${k}: ${limits(l)}`)],
    ["Weekends compared apart, in", [c.weekend_baseline_tz]],
  ];
  return all.flatMap(([label, said]) => { const kept = said.filter((s): s is string => !!s); return kept.length ? [[label, kept] as [string, string[]]] : []; });
}

/** What the team wrote down about this dataset, beside the measures it is checked against. */
export function ContractPanel({ dataset, changes }: { dataset: string; changes: number }) {
  const { data, problem } = useRead<Contract>(`/api/contract?${new URLSearchParams({ dataset })}`, changes);
  return (
    <aside className="contract" aria-labelledby="contract-h">
      <h2 id="contract-h">What the contract expects</h2>
      {problem && <p className="form-error">{problem}</p>}
      {data?.missing && (
        <p>No readable contract. Sentinel cannot check this dataset against written rules, and approving a fix asks you to type the incident id.</p>
      )}
      {data && !data.missing && (
        <>
          <dl>
            {terms(data).map(([label, said]) => <div key={label}><dt>{label}</dt>{said.map((s) => <dd key={s}>{s}</dd>)}</div>)}
          </dl>
          <p className="hint">Row counts and null rates without a limit here are compared with earlier runs. Nothing else is checked.</p>
        </>
      )}
    </aside>
  );
}
