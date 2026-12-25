/** How a measure is named and its numbers written, the same on every page. */

export type Band = { low: number | null; high: number | null };

const NAMES: Record<string, string> = {
  row_count_bounds: "Row count", freshness_minutes: "Freshness", duration_seconds: "Job duration",
  "uniqueness.duplicate_rate": "Duplicate rows", "external.sentinel_run_missing": "Missing run",
};
const SHARES = new Set(["null_rate", "uniqueness", "rule", "accepted_values"]); // fractions, read as percentages

/** "row_count" as "Row count", "null_rate.amount" as "Null rate, amount", "operational.job_failed" as "Job failed". */
export function measure(metric: string): string {
  if (NAMES[metric]) return NAMES[metric];
  const [name, ...rest] = metric.split(".");
  const column = rest.join(".");
  const words = (name === "operational" && column ? column : name).replace(/_/g, " ");
  const said = words.charAt(0).toUpperCase() + words.slice(1);
  return column && name !== "operational" ? `${said}, ${column}` : said;
}

export const num = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 3 });

/** 108 as "1 min 48 s". */
export function duration(seconds: number): string {
  if (seconds < 10 && seconds % 1) return `${num(Number(seconds.toFixed(1)))} s`;
  const s = Math.round(seconds), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  if (h) return m ? `${h} h ${m} min` : `${h} h`;
  return m ? (s % 60 ? `${m} min ${s % 60} s` : `${m} min`) : `${s} s`;
}

export function amount(metric: string, v: number | null): string {
  if (v === null) return "No value";
  if (metric === "duration_seconds" || metric === "operational.slow" || metric === "operational.timeout") return duration(v);
  if (metric === "freshness_minutes") return `${num(Math.round(v * 10) / 10)} min`;
  if (SHARES.has(metric.split(".")[0])) return `${(v * 100).toLocaleString(undefined, { maximumFractionDigits: v && Math.abs(v) < 0.01 ? 2 : 1 })}%`;
  return num(metric.startsWith("row_count") ? Math.round(v) : v);
}

/** The range a measure should stay in, in words. */
export function expected(metric: string, band: Band | null): string {
  if (!band) return "No limit";
  const low = band.low !== null && !(band.low <= 0 && metric !== "row_count" && !metric.startsWith("mean_range")) ? band.low : null;
  const floor = metric === "row_count" && low !== null ? Math.max(0, low) : low; // a count is never below zero
  if (band.high === null) return floor === null ? "No limit" : `from ${amount(metric, floor)}`;
  if (floor === null) return band.high === 0 ? amount(metric, 0) : `up to ${amount(metric, band.high)}`;
  return `${amount(metric, floor)} to ${amount(metric, band.high)}`;
}
